"""Opt-in desktop commercial pilot. No raw device IDs/paths in the ledger."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import uuid
from urllib.error import HTTPError
from .client import Client
from .connection import APPLE

PAID_ACTIONS={"apps_install","migration_copy","ios_backup_create"}


class BillingError(RuntimeError):
    pass


def scope(action,args,brand):
    if action=="apps_install":
        apps,job,consent=args
        if brand==APPLE or len(apps)!=1 or consent is not True:
            raise BillingError("В коммерческом пилоте выбирайте одно APK за операцию.")
        return dict(service="app.install",platform="android",method="apk_verified",expected_count=1,app=apps[0].package)
    if action=="migration_copy":
        package,job,consent=args
        if brand==APPLE or consent is not True or package.target_platform!="android":
            raise BillingError("Неподдерживаемая платная операция.")
        cross=package.source_platform=="ios"
        return dict(service="data.migrate",platform="cross" if cross else "android",
                    method="ios_android_hash_copy" if cross else "android_hash_copy",expected_count=len(package.plan.entries))
    if action=="ios_backup_create":
        directory,job,consent=args
        if brand!=APPLE or consent is not True:
            raise BillingError("Неподдерживаемая платная операция.")
        return dict(service="backup.create",platform="ios",method="encrypted_backup",expected_count=1)
    raise BillingError("Услуга не включена в коммерческий пилот.")


def evidence(action,scope,result=None):
    total=scope["expected_count"]
    kind={"apps_install":"apk","migration_copy":"files","ios_backup_create":"backup"}[action]
    count=0
    outcome="uncertain"
    if result is not None:
        if action=="apps_install":
            rows=result.outcomes
            if len(rows)==1 and rows[0].app.package==scope["app"]:
                state=rows[0].status
                count=int(state=="installed")
                if result.disconnected or state=="uncertain":
                    outcome="uncertain"
                elif state=="installed":
                    outcome="complete"
                elif state=="pending":
                    outcome="cancelled"
                else:
                    outcome="failed"
        elif action=="migration_copy":
            count=result.copied
            if result.disconnected or len(result.outcomes)!=total:
                outcome="uncertain"
            elif count==total:
                outcome="complete"
            elif count:
                outcome="partial"
            elif all(o.status=="pending" for o in result.outcomes):
                outcome="cancelled"
            else:
                outcome="failed"
        elif action=="ios_backup_create":
            if result.status=="baseline_created" and result.files>0 and result.size>0:
                count=1; outcome="complete"
            elif result.status=="cancelled":
                outcome="cancelled"
            else:
                outcome="uncertain"
    return dict(kind=kind,outcome=outcome,expected=total,verified_count=count)


@dataclass(frozen=True)
class Billed:
    result: object
    notice: str


class Journal:
    def __init__(self,path,account):
        self.path=Path(path).expanduser()
        self.account=account
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.path.is_symlink():
            raise BillingError("Небезопасный журнал.")
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|getattr(os,"O_NOFOLLOW",0),0o600)
        os.close(fd)
        os.chmod(self.path,0o600)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS pending(account TEXT PRIMARY KEY,request TEXT NOT NULL,op TEXT,evidence TEXT)")

    def connect(self):
        return sqlite3.connect(self.path,timeout=10)

    def get(self):
        with self.connect() as db:
            row=db.execute("SELECT request,op,evidence FROM pending WHERE account=?",(self.account,)).fetchone()
        return row

    def begin(self,request):
        try:
            with self.connect() as db:
                db.execute("INSERT INTO pending(account,request) VALUES(?,?)",(self.account,request))
        except sqlite3.IntegrityError as exc:
            raise BillingError("Есть незавершённая операция. Проверьте коммерческий учёт.") from exc

    def record(self,request,op,ev=None):
        with self.connect() as db:
            if db.execute("UPDATE pending SET op=?,evidence=? WHERE account=? AND request=?",(op,json.dumps(ev) if ev else None,self.account,request)).rowcount!=1:
                raise BillingError("Журнал изменился. Операция требует сверки.")

    def clear(self,request):
        with self.connect() as db:
            db.execute("DELETE FROM pending WHERE account=? AND request=?",(self.account,request))


class Billing:
    def __init__(self,url,token,journal_path,*,seller=None):
        self.client=Client(url,token)
        self.seller=seller
        identity=("seller:"+seller["station_id"]+":"+seller["employee_id"]) if seller else token
        self.journal=Journal(journal_path,hashlib.sha256((self.client.url+"\n"+identity).encode()).hexdigest())

    def logout(self):
        if self.seller:self.client.req("/v2/staff/logout",{})

    def require_session(self):
        if self.seller:
            r=self.client.req("/v2/overview")
            if not isinstance(r,dict) or r.get("employee")!=self.seller["employee"]:
                raise BillingError("Сессия продавца не подтверждена.")

    def track(self,action,operation):
        if not self.seller:return operation()
        request=uuid.uuid4().hex
        receipt=self.client.req("/v2/staff/activity/start",{"request":request,"action":action})
        if not isinstance(receipt,dict) or receipt.get("status")!="started" or not isinstance(receipt.get("id"),str):
            raise BillingError("Учёт продавца не подтверждён. Действие не начато.")
        try:result=operation()
        except Exception:
            try:self.client.req("/v2/staff/activity/finish",{"activity":receipt["id"],"status":"error"})
            except Exception:pass
            raise
        try:self.client.req("/v2/staff/activity/finish",{"activity":receipt["id"],"status":"returned"})
        except Exception:
            return Billed(result,"Технический вызов завершён; серверный отчёт не подтверждён. Не повторяйте услугу.")
        return result

    def overview(self):
        data=self.client.req("/v2/overview")
        return {"account":data,"history":self.client.req("/v2/history"),"pending":bool(self.journal.get())}

    def reconcile(self):
        pending=self.journal.get()
        if not pending:
            return "Нет локальных незавершённых запросов."
        request,op,raw=pending
        found=self.client.req("/v2/lookup",{"request":request})
        if found is None:
            return "Запрос не найден. Администратору нужно сверить журнал; повтор не разрешён."
        if op is not None and found["id"]!=op:
            raise BillingError("Идентификатор операции не совпал.")
        if raw and found["evidence"] is not None and found["evidence"]!=json.loads(raw):
            raise BillingError("Отчёт на сервере не совпадает с локальным журналом. Нужна ручная сверка.")
        if found["status"]!="reserved" or found["evidence"] is not None:
            self.journal.clear(request)
            return "Запрос сверён; статус указан в истории."
        if raw:
            ev=json.loads(raw)
            receipt=self.client.req("/v2/evidence",{"op":found["id"],"evidence":ev})
            self.check_receipt(receipt,found["id"],ev)
            self.journal.clear(request)
            return "Результат повторно отправлен. Устройство не изменялось."
        return "Резерв без результата. Требуется сверка администратора; устройство не трогаем."

    @staticmethod
    def check_receipt(receipt,op,ev):
        if not isinstance(receipt,dict) or receipt.get("id")!=op or receipt.get("evidence")!=ev or receipt.get("status") not in ("reserved","succeeded","failed","cancelled"):
            raise BillingError("Ответ о результате не подтверждён. Требуется сверка.")

    def execute(self,action,args,brand,quote,operation):
        s=scope(action,args,brand)
        request=uuid.uuid4().hex
        self.journal.begin(request)
        try:
            op=self.client.req("/v2/start",dict(s,request=request,quote=quote))
        except HTTPError as exc:
            if exc.code in (400,403,409):
                self.journal.clear(request)
                raise BillingError("Резерв отклонён: проверьте баланс, тариф, каталог и доступ. Услуга не начата.") from None
            raise BillingError("Ответ о резерве не получен. Услуга не начата; нужна сверка.") from None
        except Exception:
            raise BillingError("Ответ о резерве не получен. Услуга не начата; нужна сверка.") from None
        unit={"wallet":"wallet","credits":"credits","internal":"none","unlimited":"none"}[quote["plan"]]
        amount=quote["price"] if unit=="wallet" else quote["units"] if unit=="credits" else 0
        if (op.get("status")!="reserved" or op.get("request")!=request or
                op.get("amount")!=amount or op.get("unit")!=unit or op.get("reference_price")!=quote["price"] or
                any(op.get(k)!=s.get(k) for k in ("service","platform","method","app"))):
            raise BillingError("Резерв не подтверждён; услуга не начата.")
        self.journal.record(request,op["id"])
        try:
            result=operation()
            ev=evidence(action,s,result)
        except Exception:
            ev=evidence(action,s)
            self.journal.record(request,op["id"],ev)
            try:
                receipt=self.client.req("/v2/evidence",{"op":op["id"],"evidence":ev})
                self.check_receipt(receipt,op["id"],ev)
                self.journal.clear(request)
            except Exception:
                pass
            raise
        self.journal.record(request,op["id"],ev)
        try:
            receipt=self.client.req("/v2/evidence",{"op":op["id"],"evidence":ev})
            self.check_receipt(receipt,op["id"],ev)
            self.journal.clear(request)
        except Exception:
            return Billed(result,"Результат сохранён в локальном журнале. Нужна сверка; не повторяйте услугу.")
        status=receipt.get("status")
        notice={"reserved":"Результат отправлен. Резерв ожидает проверки администратора.",
                "failed":"Резерв освобождён. Списания нет.","cancelled":"Резерв освобождён. Списания нет.",
                "succeeded":"Результат подтверждён администратором."}.get(status,"Статус неизвестен. Проверьте историю.")
        return Billed(result,notice)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description="Local billing journal recovery; close desktop first")
    parser.add_argument("action",choices=("reconcile","clear-missing"))
    parser.add_argument("--confirmed-no-operation",action="store_true")
    args=parser.parse_args()
    b=Billing(os.getenv("MSH_URL","http://127.0.0.1:8770"),os.getenv("MSH_TOKEN",""),
              os.getenv("MSH_BILLING_JOURNAL",str(Path.home()/".mobile-service-hub"/"billing.sqlite3")))
    if args.action=="reconcile":
        print(b.reconcile())
    elif not args.confirmed_no_operation:
        parser.error("Independent administrative confirmation required")
    else:
        p=b.journal.get()
        if p is not None:
            if b.client.req("/v2/lookup",{"request":p[0]}) is not None:
                parser.error("Server operation exists. Review and reconcile instead.")
            b.journal.clear(p[0])
        print("Missing request cleared. No device operation executed.")
