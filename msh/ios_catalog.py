"""Public metadata only. Historical observations never imply present installability."""
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import json
import re
from urllib.parse import urlsplit

PATH = Path(__file__).resolve().parent.parent / "catalog" / "ios.json"
CATEGORIES = {"finance", "social", "games", "media", "utilities", "government", "shopping", "other"}
STATES = {"removed", "listed", "unavailable", "service_suspended"}
MAX_APPS = 20000


@dataclass(frozen=True)
class Observation:
    region: str
    day: str
    state: str
    source: str
    note: str


@dataclass(frozen=True)
class App:
    key: str
    name: str
    category: str
    bundle_id: str | None
    store_id: str | None
    observations: tuple
    versions: tuple
    authorization: str
    tests: tuple

    def latest(self, region):
        matches = [o for o in self.observations if o.region == region]
        return max(matches, key=lambda o: o.day, default=None)


def require(value, message):
    if not value:
        raise ValueError(message)


def valid_url(value):
    if not isinstance(value,str) or len(value)>2048:
        return False
    parsed=urlsplit(value)
    return parsed.scheme=="https" and bool(parsed.hostname) and not parsed.username and not parsed.password


def valid_date(value):
    return isinstance(value,str) and date.fromisoformat(value).isoformat()==value and value<=date.today().isoformat()


def load(path=PATH):
    path=Path(path)
    require(path.stat().st_size <= 32*1024*1024,"Catalog too large")
    data=json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data,dict) and data.get("schema")==1 and isinstance(data.get("apps"),list),"Invalid catalog")
    require(len(data["apps"])<=MAX_APPS,"Catalog too large")
    apps=[]; keys=set()
    for row in data["apps"]:
        key,name,cat=row["key"],row["name"],row["category"]
        require(isinstance(key,str) and re.fullmatch(r"[a-z0-9-]{1,100}",key) and key not in keys,"Duplicate or invalid key")
        require(isinstance(name,str) and 0<len(name)<=200 and name.isprintable() and cat in CATEGORIES,"Invalid metadata")
        bundle=row.get("bundle_id"); store=row.get("store_id")
        require(bundle is None or isinstance(bundle,str) and re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+",bundle),"Invalid bundle")
        require(store is None or isinstance(store,str) and re.fullmatch(r"[0-9]{1,20}",store),"Invalid store ID")
        observations=[]; seen=set()
        for o in row["observations"]:
            require(re.fullmatch(r"[a-z]{2}",o["region"]) and valid_date(o["day"]) and o["state"] in STATES and valid_url(o["source"]),"Invalid observation")
            require(isinstance(o["note"],str) and len(o["note"])<=1000,"Invalid note")
            identity=(o["region"],o["day"])
            require(identity not in seen,"Conflicting observation")
            seen.add(identity); observations.append(Observation(**o))
        # This milestone deliberately cannot certify package rights or physical tests.
        require(row.get("authorization")=="unverified" and row.get("versions")==[] and row.get("tests")==[],"Unsupported certification in schema 1")
        keys.add(key)
        apps.append(App(key,name,cat,bundle,store,tuple(observations),(),"unverified",()))
    return tuple(apps)


def search(apps, query="", region=None, category=None, state=None):
    q=query.strip().casefold()
    result=[]
    for app in apps:
        if category and app.category!=category:
            continue
        if q and q not in " ".join((app.name,app.key,app.bundle_id or "",app.store_id or "")).casefold():
            continue
        obs=app.latest(region) if region else None
        if state and (obs.state if obs else "unknown")!=state:
            continue
        result.append(app)
    return tuple(sorted(result,key=lambda a:a.name.casefold()))


def describe(app, region):
    obs=app.latest(region)
    labels={"removed":"Сообщалось об удалении","listed":"Карточка была доступна",
            "unavailable":"Сообщалось о недоступности","service_suspended":"Сообщалось о прекращении работы сервиса"}
    history=labels[obs.state]+" · "+obs.day+"\n"+obs.note if obs else "Нет наблюдений для выбранного региона."
    previous=sorted((o for o in app.observations if o.region==region and o!=obs),key=lambda o:o.day,reverse=True)
    if previous:
        history += "\n\nПредыдущие наблюдения:\n"+"\n".join(
            o.day+" — "+labels[o.state]+": "+o.note for o in previous)
    return (history+"\n\nТекущая доступность загрузки: не подтверждена.\n"
            "Права на пакет: не проверены.\nУстановка и запуск: не проверены на устройстве.\n"
            "Bundle ID: "+(app.bundle_id or "не установлен")+"\nApp Store ID: "+(app.store_id or "не установлен"))


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser(description="Validate a local iOS metadata catalog")
    parser.add_argument("path",nargs="?",default=str(PATH))
    args=parser.parse_args()
    try:
        apps=load(args.path)
    except (ValueError,OSError,TypeError,KeyError) as exc:
        parser.exit(1,"Catalog validation failed: "+type(exc).__name__+"\n")
    print(f"Validated: {len(apps)} apps, {sum(len(a.observations) for a in apps)} observations")
