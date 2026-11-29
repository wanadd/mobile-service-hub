"""Server-rendered local administration UI. No third-party scripts or public deployment."""
import argparse
import datetime as dt
import getpass
import html
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit, urlencode
from .admin import Admin, ROLES
from .core import Denied, Conflict, ident
from .server import BoundedServer
from . import business

COOKIE="msh_admin"
CSS="""
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#20313a;font:15px system-ui,sans-serif}header{background:#103d46;color:white;padding:20px 32px;display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}header a{color:white}main{max-width:1440px;margin:auto;padding:24px}h1{font-size:26px;margin:0 0 16px}h2{font-size:20px;margin:0 0 14px}h3{font-size:16px}section{background:white;border:1px solid #dce4e7;border-radius:12px;padding:20px;margin:16px 0}nav{display:flex;gap:12px;flex-wrap:wrap;margin:12px 0}nav a{color:#075f67}a{color:#075f67}form{display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin:10px 0}label{display:flex;flex-direction:column;gap:4px;font-size:13px}input,select,button{font:inherit;border:1px solid #b7c8ce;border-radius:6px;padding:9px;max-width:100%}button{background:#075f67;color:white;border:0;cursor:pointer}button.danger{background:#9d3333}input[type=checkbox]{width:auto}table{border-collapse:collapse;width:100%;font-size:13px}td,th{text-align:left;padding:9px;border-bottom:1px solid #e5ebed;overflow-wrap:anywhere;vertical-align:top}th{background:#f4f7f8}.scroll{overflow:auto}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}.metric{background:#fff;border:1px solid #dce4e7;border-radius:10px;padding:16px}.metric strong{display:block;font-size:25px;margin-top:8px}.muted{color:#52656e}.warning{background:#fff5e1;padding:12px;border-radius:8px}code{overflow-wrap:anywhere}details{margin:10px 0}summary{cursor:pointer;color:#075f67}header form{margin:0}.login{max-width:480px;margin:8vh auto}pre{white-space:pre-wrap;overflow-wrap:anywhere} @media(max-width:650px){main{padding:12px}header{padding:16px}section{padding:12px}}
"""

def esc(v):
    return html.escape("" if v is None else str(v),quote=True)

def money(v):
    sign="-" if v<0 else ""
    v=abs(v)
    return sign+f"{v//100:,}.{v%100:02d} ₽".replace(","," ")

def hidden(name,value):
    return f'<input type="hidden" name="{esc(name)}" value="{esc(value)}">'

def field(name,label,kind="text",value="",required=True):
    return f'<label>{esc(label)}<input name="{esc(name)}" type="{kind}" value="{esc(value)}" {"required" if required else ""} maxlength="500"></label>'

def select(name,label,options):
    return f'<label>{esc(label)}<select name="{esc(name)}" required>'+''.join(f'<option value="{esc(k)}">{esc(v)}</option>' for k,v in options)+'</select></label>'

def form(csrf,action,body,title,*,danger=False):
    return '<form method="post" action="/action">'+hidden("csrf",csrf)+hidden("action",action)+body+f'<button class="{"danger" if danger else ""}">{esc(title)}</button></form>'

def table(headers,rows):
    return '<div class="scroll"><table><thead><tr>'+''.join(f'<th>{esc(x)}</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{esc(x)}</td>' for x in row)+'</tr>' for row in rows)+'</tbody></table></div>'

def page(title,body,head=""):
    return '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(title)+'</title><style>'+CSS+'</style></head><body><header><strong>Mobile Service Hub · Admin</strong>'+head+'</header><main>'+body+'</main></body></html>'

def business_panel(d,csrf,write,orgs,stores,emps):
    b=d["business"];tot=b["totals"];out=['<section id="business"><h2>Продажи, планы и мотивация</h2><p class="muted">Управленческий учёт: подтверждённые услуги с отдельно внесённой оплатой клиента. Не касса и не бухгалтерский учёт. Прямые затраты указываются полностью, включая стоимость Hub, если применимо.</p>']
    out.append('<div class="grid">'+''.join(f'<div class="metric">{esc(k)}<strong>{esc(v)}</strong></div>' for k,v in (("Учтённых услуг",tot["units"]),("Выручка",money(tot["revenue"])),("Прямые затраты",money(tot["cost"])),("Валовая маржа",money(tot["margin"])),("Без записи оплаты",b["pending_count"])))+'</div>')
    for alert in b["alerts"]:
        names={"unrecorded":"Подтверждённых услуг без записи оплаты","past_goal_unmet":"План завершённого месяца не достигнут","current_goal_not_reached":"Планы текущего месяца пока не достигнуты"}
        out.append('<p class="warning">'+esc(names[alert["kind"]])+': '+esc(alert["count"])+'</p>')
    query={"days":b["days"],"month":b["month"]}
    if d["org"]:query["org"]=d["org"]
    out.append('<a href="/business.csv?'+esc(urlencode(query))+'">Скачать CSV: продажи по группам</a>')
    out.append('<form method="get" action="/">'+(hidden("org",d["org"]) if d["org"] else "")+hidden("days",b["days"])+field("month","Месяц плана (UTC)","month",b["month"])+'<button>Показать планы</button></form>')
    for kind,title in (("store","Магазины"),("employee","Продавцы"),("service","Услуги")):
        out.append('<h3>'+title+'</h3>'+table(["Организация","Название","Услуги","Выручка","Затраты","Маржа"],[(r["organization"],r["name"],r["units"],money(r["revenue"]),money(r["cost"]),money(r["margin"])) for r in b["groups"][kind]]))
    out.append('<h3>Планы на '+esc(b["month"])+'</h3><p class="muted">Премия — оценка по текущей ставке от положительной месячной маржи продавца; не начисление зарплаты. План не выполнен — не означает просрочку до окончания месяца.</p>')
    out.append(table(["Организация","Тип","Название","Услуг факт / план","Выручка факт / план","Выполнение выручки","Ставка","Оценка премии"],[(g["organization"],"Магазин" if g["kind"]=="store" else "Продавец",g["name"],f'{g["actual"]["units"]} / {g["units"]}',money(g["actual"]["revenue"])+" / "+money(g["revenue"]),str(g["revenue_pct"])+"%" if g["revenue_pct"] is not None else "—",f'{g["bonus_bps"]/100:.2f}%',money(g["estimated_bonus"])) for g in b["goals"]]))
    confirm='<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю данные</label>'
    if write:
        for kind,targets,title in (("store",stores,"План магазина"),("employee",emps,"План продавца и премия")):
            if targets:
                out.append(form(csrf,"business_goal",hidden("kind",kind)+select("target",title,targets)+field("month","Месяц","month",b["month"])+field("units","План услуг","number","0")+field("revenue_rub","План выручки, ₽","text","0")+(field("bonus_pct","Премия от маржи, %","text","0") if kind=="employee" else hidden("bonus_pct","0"))+confirm,"Сохранить план"))
        if orgs:
            out.append(form(csrf,"business_tariff",select("org","Организация",orgs)+select("service","Услуга",[(r["id"],r["name"]) for r in d["services"]])+field("price_rub","Рекомендованная цена, ₽")+field("cost_rub","Прямые затраты, ₽")+confirm,"Сохранить справочную цену"))
    out.append('<h3>Справочные цены сети</h3>'+table(["Организация","Услуга","Цена","Прямые затраты"],[(r["organization"],r["service"],money(r["price"]),money(r["cost"])) for r in b["tariffs"]]))
    out.append('<h3>Требуют учёта оплаты (до 200 последних)</h3><p class="muted">Всего: '+esc(b["pending_count"])+'. Внести можно только подтверждённую услугу с персональным кодом. Суммы вводятся после проверки фактической оплаты.</p>')
    if write and b["pending"]:
        choices=[(r["id"],r["store"]+" · "+r["employee"]+" · "+r["service"]+" · "+r["id"][:8]+(" · ориентир "+money(r["suggested_price"])+" / "+money(r["suggested_cost"]) if r["suggested_price"] is not None else "")) for r in b["pending"]]
        out.append(form(csrf,"retail_record",select("op","Подтверждённая операция",choices)+field("amount_rub","Получено от клиента, ₽")+field("cost_rub","Полные прямые затраты, ₽")+confirm,"Внести оплату"))
    out.append('<h3>Записи оплат (до 200)</h3>'+table(["Магазин","Продавец","Услуга","Дата UTC","Оплата","Затраты","Состояние"],[(r["store"],r["employee"],r["service"],r["at"],money(r["amount"]),money(r["cost"]),r["void_reason"] or "Учтена") for r in b["records"]]))
    active=[(r["id"],r["employee"]+" · "+r["service"]+" · "+money(r["amount"])+" · "+r["id"][:8]) for r in b["records"] if not r["void_reason"]]
    if write and active:
        out.append(form(csrf,"retail_void",select("id","Запись",active)+select("reason","Основание",[("refund","Полный возврат"),("correction","Исправление"),("duplicate","Дубликат"),("other","Другое")])+confirm,"Аннулировать запись",danger=True))
    out.append('</section>')
    return ''.join(out)

def dashboard(d):
    u=d["actor"];csrf=u["csrf"];owner=u["role"]=="owner";write=u["role"]!="viewer"
    summary=d["summary"]
    nav=[("overview","Обзор"),("staff","Эффективность продавцов"),("business","Продажи и мотивация"),("network","Сеть"),("catalog","Каталог и тарифы"),("operations","Операции"),("finance","Финансы"),("audit","Аудит")]
    out=['<h1>Центральная панель</h1>','<p class="warning">'+("ТЕСТОВАЯ БАЗА — виртуальные платежи, не реальные деньги." if d["sandbox"] else "Локальный пилот. Реальные платежи не подключены. Списание только после независимой проверки.")+'</p>']
    out.append('<nav>'+''.join(f'<a href="#{k}">{v}</a>' for k,v in nav)+' <a href="/report'+("?"+urlencode({"org":d["org"]}) if d["org"] else "")+'">JSON-отчёт</a></nav>')
    if owner:
        out.append('<form method="get" action="/">'+select("org","Организация",[("", "Все организации")]+[(o["id"],o["name"]) for o in d["orgs"]])+ '<button>Показать</button></form>')
        if d["org"]: out.append('<a href="/">Сбросить фильтр</a>')
    out.append('<div class="grid" id="overview">'+''.join(f'<div class="metric">{esc(label)}<strong>{esc(value)}</strong></div>' for label,value in [
        ("Операции",summary["total"]),("Подтверждено",summary["success"]),("В резерве",summary["pending"]),("Ошибки",summary["failed"]),
        ("Списано",money(summary["charged"])),("Резерв",money(summary["reserved_wallet"])),("Расход кредитов",summary["consumed"]),("Справочная стоимость",money(summary["reference"]))])+'</div>')
    orgs=[(o["id"],o["name"]+" · "+o["id"][:8]) for o in d["orgs"]]
    stores=[(s["id"],s["name"]+" · "+s["id"][:8]) for s in d["stores"]]
    emps=[(e["id"],e["name"]+" · "+e["id"][:8]) for e in d["employees"] if e["active"]]
    stations=[(s["id"],s["name"]+" · "+s["id"][:8]) for s in d["stations"] if s["active"]]
    staff=d["staff"]
    out.append('<section id="staff"><h2>Эффективность продавцов</h2><p class="muted">Только операции с персональным кодом. Период по UTC и дате начала. Подтверждённая услуга и завершение технического вызова — разные показатели. Списания сети не равны выручке магазина.</p>')
    out.append('<form method="get" action="/">'+(hidden("org",d["org"]) if d["org"] else "")+select("days","Период (дней)",[(n,str(n)+(" (выбран)" if n==staff["days"] else "")) for n in (staff["days"],)+tuple(x for x in (1,7,30,90) if x!=staff["days"])])+'<button>Показать</button></form>')
    def metrics(r):
        final=r["success"]+r["failed"]+r["cancelled"]
        return (r["total"],r["success"],r["failed"],r["cancelled"],r["pending"],f'{100*r["success"]/final:.1f}%' if final else "—",money(r["charged"]),money(r["reference"]),r["activity"],r["returned"],r["errors"],r["incomplete"])
    cols=["Операций","Подтв.","Ошибка","Отмена","Ожидают","Успех завершённых","Списано","Справочная стоимость","Тех. вызовов","Возврат","Исключение","Не завершено"]
    out.append(table(["Организация","Магазин","Продавец","Код"]+cols,[(r["org_name"],r["store_name"],r["name"],"Выдан" if r["code_issued"] else "Нет")+metrics(r) for r in staff["employees"]]))
    out.append('<h3>По магазинам</h3>'+table(["Организация","Магазин"]+cols,[(r["organization"],r["name"])+metrics(r) for r in staff["stores"]]))
    states={"recent":"Недавняя связь","stale":"Нет свежего подтверждения","unknown":"Не проверено","disabled":"Отключено"}
    counts={k:sum(r["state"]==k for r in staff["presence"]) for k in states}
    def presence_utc(value):
        try:return dt.datetime.fromtimestamp(value,dt.timezone.utc).isoformat(timespec="seconds")
        except (ValueError,TypeError,OverflowError,OSError):return "—"
    out.append('<h3>Связь с рабочими местами (до 1000)</h3><p class="muted">Последняя связь не доказывает присутствие продавца или рабочее время. При длительной операции статус может устареть. Обновите страницу для нового снимка.</p><div class="grid">'+''.join('<div class="metric">'+esc(label)+'<strong>'+str(counts[k])+'</strong></div>' for k,label in states.items())+'</div>'+table(["Организация","Магазин","ПК","Последний продавец","Связь","Последний сигнал UTC"],[(r["org_name"],r["store_name"],r["name"],r["employee"],states[r["state"]],presence_utc(r["seen"])) for r in staff["presence"]]))
    out.append('<details><summary>По продавцам и услугам (до 2000 групп)</summary>'+table(["Магазин","Продавец","Услуга","Всего","Подтверждено","Ошибки","Отмены","Ожидают"],[(r["store_name"],r["name"],r["service"],r["total"],r["success"],r["failed"],r["cancelled"],r["pending"]) for r in staff["by_service"]])+'</details>')
    out.append('<p class="muted">Старые операции без входа по коду (не включены в персональный KPI): '+esc(staff["unattributed_legacy"])+'</p></section>')
    out.append(business_panel(d,csrf,write,orgs,stores,emps))
    out.append('<section id="network"><h2>Организации и рабочие места</h2>')
    out.append(table(["Организация","ID","Тариф","Баланс","Кредиты","До","Активна"],[(o["name"],o["id"],o["plan"],money(o["wallet"]),o["credits"],o["expires"],o["active"]) for o in d["orgs"]]))
    if owner:
        out.append(form(csrf,"org",field("name","Название")+select("plan","Тариф",[(k,k) for k in ("internal","wallet","credits","unlimited")])+field("days","Дней для безлимита","number","30"),"Создать организацию"))
        if orgs:
            out.append(form(csrf,"disable_org",select("org","Организация",orgs)+'<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю отключение</label>',"Отключить организацию",danger=True))
    out.append('<h3>Магазины</h3>'+table(["Магазин","ID","Организация"],[(s["name"],s["id"],s["org"]) for s in d["stores"]]))
    if write and orgs: out.append(form(csrf,"store",select("org","Организация",orgs)+field("name","Название магазина"),"Добавить магазин"))
    out.append('<h3>Сотрудники</h3>'+table(["Сотрудник","ID","Магазин","Активен"],[(e["name"],e["id"],e["store"],e["active"]) for e in d["employees"]]))
    if write and stores: out.append(form(csrf,"employee",select("store","Магазин",stores)+field("name","Имя сотрудника"),"Добавить сотрудника"))
    if write and emps: out.append(form(csrf,"disable_employee",select("id","Сотрудник",emps)+'<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю</label>',"Отключить",danger=True))
    if write and emps:
        confirm='<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю; выдача первого кода включает обязательный вход продавцов во всей организации</label>'
        out.append(form(csrf,"issue_seller_code",select("id","Продавец",emps)+confirm,"Выдать / заменить персональный код"))
        out.append(form(csrf,"revoke_seller_code",select("id","Продавец",emps)+'<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю отзыв кода</label>',"Отозвать код",danger=True))
    out.append('<h3>Рабочие места</h3>'+table(["ПК","ID","Магазин","Сотрудник","Активно"],[(s["name"],s["id"],s["store"],s["employee"],s["active"]) for s in d["stations"]]))
    if write and stores and emps:
        out.append(form(csrf,"station",select("store","Магазин",stores)+select("employee","Сотрудник того же магазина",emps)+field("name","Название ПК"),"Выпустить токен станции"))
    if write and stations:
        for a,title in (("rotate_station","Заменить токен"),("revoke_station","Отозвать токен")):
            out.append(form(csrf,a,select("id","Рабочее место",stations)+'<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю</label>',title,danger=True))
    out.append('</section><section id="catalog"><h2>Каталог и тарифы</h2><p class="muted">Серверные метаданные. Не подтверждают права распространения или установку.</p>')
    out.append(table(["Приложение","ID","Платформа","Статус"],[(a["name"],a["id"],a["platform"],a["status"]) for a in d["apps"]]))
    if owner: out.append(form(csrf,"app",field("id","Bundle / package ID")+field("name","Название")+select("platform","Платформа",[("android","Android"),("ios","iOS")])+field("source","Документированный источник (без персональных данных)"),"Добавить запись"))
    if owner and d["apps"]:
        apps=[(a["id"],a["name"]+" · "+a["id"]) for a in d["apps"]]
        out.append(form(csrf,"app_edit",select("id","Приложение",apps)+field("name","Новое название")+field("source","Источник"),"Обновить метаданные"))
        out.append(form(csrf,"app_state",select("id","Приложение",apps)+select("status","Статус",[("disabled","Отключено"),("unverified","Не проверено")]),"Изменить статус"))
    repo=d["distribution"]
    out.append('<h3>Репозиторий версий</h3><p class="muted">Импорт через защищённый локальный CLI. Новые версии выключены; доступ только по разрешению организации. Наблюдения станции не являются доказательством установки.</p>')
    out.append(table(["ID","Приложение","Версия / сборка","Метод","SHA-256","Байт","Документы","Состояние"],[(r["id"],r["name"],r["version"]+" / "+r["build"],r["method"],r["sha256"],r["size"],"Записаны оператором" if r.get("review_status")=="operator_documented" else "Отдельная проверка не записана",{"withdrawn":"Отозвана","inactive":"Выключена","active":"Активна"}.get(r.get("lifecycle"),"Неизвестно")) for r in repo["releases"]]))
    if owner:
        out.append('<p class="muted">Ссылки на документы и совпадение подписи — запись проверки оператора, не юридическое заключение. Новый импорт не публикуется автоматически.</p>')
        out.append(table(["Версия","Документ издателя","Документ прав","SHA-256 комплекта доказательств"],[(r["id"],r["review_evidence"]["publisher_ref"],r["review_evidence"]["rights_ref"],r["review_evidence"]["evidence_sha256"]) for r in repo["releases"] if "review_evidence" in r]))
    if owner and repo["releases"]:
        rel=[(r["id"],r["name"]+" "+r["version"]+" / "+r["build"]) for r in repo["releases"] if r.get("lifecycle")!="withdrawn"]
        confirm='<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю права и действие</label>'
        if rel:
            out.append(form(csrf,"release_state",select("release","Версия",rel)+select("active","Публикация",[("0","Отключить"),("1","Включить")])+confirm,"Изменить публикацию"))
            out.append(form(csrf,"release_withdraw",select("release","Версия",rel)+select("reason","Причина",[("integrity","Целостность"),("signer","Подпись"),("rights","Права"),("compatibility","Совместимость"),("other","Другое")])+confirm,"Отозвать версию и все разрешения",danger=True))
        if orgs and rel:
            out.append(form(csrf,"release_grant",select("release","Версия",rel)+select("org","Организация",orgs)+select("active","Доступ",[("0","Отозвать"),("1","Разрешить")])+confirm,"Изменить доступ"))
        out.append(table(["Версия","Организация","Доступ"],[(r["release"],r["org"],r["active"]) for r in repo["grants"]]))
        audit_rel=[(r["id"],r["name"]+" "+r["version"]+" / "+r["build"]) for r in repo["releases"]]
        out.append(form(csrf,"repository_check",select("release","Версия для проверки",audit_rel),"Проверить целостность файла"))
    out.append(table(["Версия","Модель","iOS","Сообщённый результат","Станций"],[(r["release"],r["product"],r["ios"],r["status"],r["reports"]) for r in repo["observations"]]))
    out.append(table(["Услуга","Цена","Кредиты"],[(s["name"],money(s["price"]),s["units"]) for s in d["services"]]))
    if owner:
        out.append(form(csrf,"price",select("service","Услуга",[(s["id"],s["name"]) for s in d["services"]])+field("price","Цена, копейки","number")+field("units","Единицы","number"),"Изменить цену"))
        unlimited=[(o["id"],o["name"]) for o in d["orgs"] if o["plan"]=="unlimited"]
        if unlimited: out.append(form(csrf,"renew",select("org","Подписка",unlimited)+field("days","Дополнительные дни","number","30")+'<label><input type="checkbox" name="confirmed" value="yes" required> Подтверждаю продление</label>',"Продлить"))
    out.append('</section><section id="operations"><h2>Операции (последние 200)</h2>')
    out.append(table(["ID","Организация","Услуга","Приложение","Статус","Резерв/сумма","Результат","Дата"],[(o["id"],o["org"],o["service"],o["app"],o["status"],f'{o["amount"]} {o["unit"]}',o["payload"],o["created"]) for o in d["operations"]]))
    pending=[(o["id"],o["service"]+" · "+o["id"][:8]) for o in d["operations"] if o["status"]=="reserved"]
    if owner and pending:
        out.append('<p class="warning">Проверяйте реальный результат независимо от отчёта станции. Неполные и неопределённые результаты списывать нельзя.</p>')
        out.append(form(csrf,"review",select("op","Операция",pending)+select("decision","Решение",[("cancelled","Освободить резерв"),("succeeded","Подтвердить списание")])+'<label><input type="checkbox" name="confirmed" value="yes" required> Независимая проверка выполнена</label>',"Зафиксировать решение",danger=True))
    out.append('</section><section id="finance"><h2>Финансовый журнал (последние 200)</h2>')
    for dimension,title in (("service","По услугам"),("app","По приложениям"),("store","По магазинам"),("platform","По платформам"),("plan","По тарифам")):
        out.append('<details><summary>'+esc(title)+'</summary>'+table(["Ключ","Всего","Успех","Ошибка"],[(r["key"],r["total"],r["success"],r["failed"]) for r in d["groups"][dimension]])+'</details>')
    out.append(table(["Дата","Организация","Операция","Тип","Единица","Изменение"],[(l["at"],l["org"],l["op"],l["kind"],l["unit"],l["delta"]) for l in d["ledger"]]))
    if d["sandbox"]:
        out.append('<h3>Симулятор платежей</h3><p class="warning">Не подключён к банку. Только виртуальные единицы отдельной тестовой базы.</p>')
        out.append(table(["ID","Организация","Сумма","Единица","Статус"],[(p["id"],p["org"],p["amount"],p["unit"],p["status"]) for p in d["payments"]]))
        if owner and orgs:
            out.append(form(csrf,"payment_create",hidden("id",ident())+select("org","Организация",orgs)+select("unit","Единица",[("wallet","Копейки"),("credits","Кредиты")])+field("amount","Сумма","number"),"Создать тестовый платёж"))
            payments=[(p["id"],p["id"][:8]+" · "+str(p["amount"])) for p in d["payments"] if p["status"]=="pending"]
            if payments: out.append(form(csrf,"payment_finish",select("id","Тестовый платёж",payments)+select("decision","Исход",[("failed","Ошибка"),("paid","Успех")]),"Симулировать результат"))
    out.append('</section><section id="audit"><h2>Аудит (последние 200)</h2>'+table(["Дата","Пользователь","Действие","Организация","Объект"],[(a["at"],a["actor"],a["action"],a["org"],a["target"]) for a in d["audit"]])+'</section>')
    head=esc(u["login"])+" · "+esc(u["role"])+'<form method="post" action="/logout">'+hidden("csrf",csrf)+'<button>Выйти</button></form>'
    return page("Mobile Service Hub",''.join(out),head)


def handler(admin,origin):
    host=urlsplit(origin).netloc
    secure=urlsplit(origin).scheme=="https"
    login_lock=threading.Lock()
    repository_lock=threading.Lock()
    attempts=[]
    class Web(BaseHTTPRequestHandler):
        def setup(self):
            super().setup();self.connection.settimeout(10)
        def log_message(self,*args): pass
        def send(self,status,body,content_type="text/html; charset=utf-8",cookie=None,location=None,attachment=None):
            data=body.encode("utf-8")
            self.send_response(status)
            for k,v in {"Content-Type":content_type,"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
                        "X-Frame-Options":"DENY","Referrer-Policy":"no-referrer",
                        "Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
                        "Content-Length":str(len(data))}.items(): self.send_header(k,v)
            if cookie: self.send_header("Set-Cookie",cookie)
            if location: self.send_header("Location",location)
            if attachment: self.send_header("Content-Disposition",'attachment; filename="'+attachment+'"')
            self.end_headers();self.wfile.write(data)
        def cookie(self,token="",expired=False):
            return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={0 if expired else 28800}"+("; Secure" if secure else "")
        def token(self):
            jar=SimpleCookie()
            try: jar.load(self.headers.get("Cookie",""))
            except Exception: return ""
            return jar[COOKIE].value if COOKIE in jar else ""
        def validate(self,post=False):
            if self.headers.get("Host")!=host:
                raise Denied("Invalid host")
            if post and self.headers.get("Origin")!=origin:
                raise Denied("Invalid origin")
        def fields(self):
            if self.headers.get("Transfer-Encoding") or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                raise ValueError("Invalid content type")
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=8192: raise ValueError("Invalid body length")
            items=parse_qs(self.rfile.read(length).decode(),keep_blank_values=True,max_num_fields=20,strict_parsing=True)
            if any(len(v)!=1 for v in items.values()): raise ValueError("Duplicate field")
            return {k:v[0] for k,v in items.items()}
        def login_page(self):
            return page("Вход",'<section class="login"><h1>Вход в панель</h1><p>Отдельная учётная запись администратора. Токен рабочего места здесь не подходит.</p><form method="post" action="/login">'+field("login","Логин")+field("password","Пароль","password")+'<button>Войти</button></form></section>')
        def do_GET(self):
            try:
                self.validate()
                p=urlsplit(self.path)
                if p.path=="/login": return self.send(200,self.login_page())
                if p.path not in ("/","/report","/business.csv"): return self.send(404,page("404","<p>Страница не найдена.</p>"))
                query=parse_qs(p.query,max_num_fields=3)
                org=query.get("org",[None])[0]
                d=admin.dashboard(self.token(),org,int(query.get("days",["30"])[0]),query.get("month",[None])[0])
                if p.path=="/business.csv":
                    return self.send(200,business.csv_report(d["business"]),"text/csv; charset=utf-8",attachment="msh-business.csv")
                if p.path=="/report":
                    d.pop("actor",None)
                    return self.send(200,json.dumps(d,ensure_ascii=False,indent=2),"application/json; charset=utf-8")
                return self.send(200,dashboard(d))
            except Denied:
                if not self.token() and self.headers.get("Host")==host: return self.send(303,"",location="/login")
                self.send(403,page("Доступ закрыт",'<p>Доступ закрыт. <a href="/login">Войти заново</a>.</p>'))
            except (ValueError,KeyError,TypeError,sqlite3.Error):
                self.send(400,page("Ошибка",'<p>Запрос не выполнен. <a href="/">Вернуться</a>.</p>'))
        def do_POST(self):
            try:
                self.validate(True)
                f=self.fields()
                if self.path=="/login":
                    with login_lock:
                        t=time.monotonic();attempts[:]=[x for x in attempts if t-x<60]
                        if len(attempts)>=12: return self.send(429,page("Ограничение","<p>Слишком много попыток входа. Повторите позже.</p>"))
                        attempts.append(t)
                    token=admin.login(f["login"],f["password"])
                    return self.send(303,"",cookie=self.cookie(token),location="/")
                if self.path=="/logout":
                    admin.logout(self.token(),f["csrf"])
                    return self.send(303,"",cookie=self.cookie(expired=True),location="/login")
                if self.path!="/action": return self.send(404,page("404","<p>Страница не найдена.</p>"))
                action=f.pop("action");csrf=f.pop("csrf")
                if action=="repository_check":
                    if not repository_lock.acquire(blocking=False):raise Conflict("Audit busy")
                    try: report=admin.repository_check(self.token(),csrf,f["release"])
                    finally:repository_lock.release()
                    row=report["results"][0]
                    labels={"hash_verified":"SHA-256 совпадает","missing":"Файл отсутствует","size_mismatch":"Размер не совпадает","hash_mismatch":"SHA-256 не совпадает","changed":"Файл изменился","not_checked_budget":"Лимит веб-проверки; используйте локальный CLI","not_checked_timeout":"Лимит времени; используйте локальный CLI","unsafe_file":"Небезопасный файл","unsafe_repository":"Небезопасный репозиторий","unreadable":"Файл недоступен","invalid_metadata":"Некорректные метаданные"}
                    return self.send(200,page("Аудит репозитория",'<section><h1>Аудит репозитория</h1>'+table(["Версия","Файл","Манифест","Старая активная Android-версия без отдельной проверки"],[(row["release"],labels.get(row["blob"],row["blob"]),row["manifest"],"Да" if row["legacy_active"] else "Нет")])+'<p>Доступ и публикация не изменены. При нарушении владелец может отозвать версию отдельно. Отсутствие ключа манифеста не означает проверку подписи.</p><a href="/#catalog">К каталогу</a></section>'))
                if action in ("retail_record","business_tariff","business_goal"):
                    for src,dst in (("amount_rub","amount"),("cost_rub","cost"),("price_rub","price"),("revenue_rub","revenue"),("bonus_pct","bonus_bps")):
                        if src in f:f[dst]=business.hundredths(f.pop(src))
                for key in ("days","price","units","amount"):
                    if key in f: f[key]=int(f[key])
                if "active" in f:f["active"]=int(f["active"])
                if "confirmed" in f: f["confirmed"]=f["confirmed"]=="yes"
                if action in ("disable_org","disable_employee","rotate_station","revoke_station","renew") and f.get("confirmed") is not True:
                    raise ValueError("Confirmation required")
                result=admin.mutate(self.token(),csrf,action,f)
                if "seller_code" in result:
                    return self.send(200,page("Код продавца",'<section><h1>Персональный код продавца</h1><p>Передайте только этому сотруднику. Показывается один раз. Старый код и сессии отозваны.</p><pre>'+esc(result["seller_code"])+'</pre><p><a href="/">Вернуться</a></p></section>'))
                if "station_token" in result:
                    return self.send(200,page("Токен станции",'<section><h1>Новый токен рабочего места</h1><p>Сохраните в защищённом месте. Повторно не показывается.</p><pre>'+esc(result["station_token"])+'</pre><p><a href="/">Вернуться</a></p></section>'))
                return self.send(303,"",location="/")
            except Denied: self.send(403,page("Доступ закрыт",'<p>Действие запрещено. <a href="/">Вернуться</a>.</p>'))
            except Conflict: self.send(409,page("Конфликт",'<p>Данные изменились или операция уже завершена. <a href="/">Обновить</a>.</p>'))
            except (ValueError,TypeError,KeyError,OverflowError,sqlite3.Error):
                self.send(400,page("Ошибка",'<p>Данные не приняты. <a href="/">Вернуться</a>.</p>'))
    return Web

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db");p.add_argument("--sandbox",action="store_true")
    sub=p.add_subparsers(dest="command",required=True)
    a=sub.add_parser("serve");a.add_argument("--port",type=int,default=8780)
    a=sub.add_parser("user");a.add_argument("login");a.add_argument("role",choices=ROLES);a.add_argument("--org")
    a=sub.add_parser("revoke-user");a.add_argument("login")
    args=p.parse_args()
    os.umask(0o077)
    admin=Admin(args.db or ("data/admin-sandbox.sqlite3" if args.sandbox else "data/commercial.sqlite3"),sandbox=args.sandbox)
    if args.command=="user":
        password=getpass.getpass("Password (14+ characters): ")
        if password!=getpass.getpass("Repeat password: "): p.error("Passwords differ")
        print(admin.create_user(args.login,password,args.role,args.org))
    elif args.command=="revoke-user":
        admin.revoke_user(args.login);print("Account revoked")
    else:
        origin=f"http://127.0.0.1:{args.port}"
        print("Admin pilot:",origin,flush=True)
        BoundedServer(("127.0.0.1",args.port),handler(admin,origin)).serve_forever()

if __name__=="__main__": main()
