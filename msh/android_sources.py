"""Curated public store references; never authorizes a binary or installation."""
from dataclasses import dataclass
import json
from pathlib import Path
from .android import PACKAGE

REVIEWED="2026-11-28"
BASE="https://www.rustore.ru/catalog/app/"
STORE_DOWNLOAD="https://www.rustore.ru/instruction"

@dataclass(frozen=True)
class Source:
    name: str
    package: str
    category: str
    publisher_page: str = ""
    @property
    def url(self):
        if not PACKAGE.fullmatch(self.package):
            raise ValueError("Invalid package")
        return BASE+self.package

SEED=(
    Source("СберБанк Онлайн","ru.sberbankmobile","Финансы","https://www.sberbank.ru/ru/person/sberbank-online"),
    Source("ВТБ Онлайн","ru.vtb24.mobilebanking.android","Финансы","https://www.vtb.ru/personal/online-servisy/vtb-online/"),
    Source("Т-Банк","com.idamob.tinkoff.android","Финансы","https://www.tbank.ru/apps/android-bank/"),
    Source("Альфа-Банк","ru.alfabank.mobile.android","Финансы","https://alfabank.ru/apps/amobile/"),
    Source("Госуслуги","ru.rostel","Государственные"),
    Source("ВКонтакте","com.vkontakte.android","Общение"),
    Source("Telegram","org.telegram.messenger.web","Общение","https://telegram.org/android"),
    Source("Одноклассники","ru.ok.android","Общение"),
    Source("VK Видео","com.vk.vkvideo","Развлечения"),
    Source("Mail","ru.mail.mailapp","Почта"),
    Source("Яндекс Браузер","com.yandex.browser","Инструменты"),
    Source("Яндекс Go","ru.yandex.taxi","Транспорт"),
    Source("Авито","com.avito.android","Покупки"),
    Source("Ozon","ru.ozon.app.android","Покупки"),
    Source("Wildberries","com.wildberries.ru","Покупки"),
)

SNAPSHOT=Path(__file__).resolve().parent.parent/"catalog"/"rustore_sources.json"
def load_snapshot(path=SNAPSHOT):
    if not path.is_file():return SEED
    if path.is_symlink() or path.stat().st_size>2*1024*1024:raise ValueError("Invalid source snapshot")
    data=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data,dict) or data.get("schema")!=1 or data.get("source")!="https://www.rustore.ru/catalog/" or not isinstance(data.get("apps"),list) or len(data["apps"])>5000:
        raise ValueError("Invalid source snapshot")
    seed={s.package:s for s in SEED}
    rows={}
    for row in data["apps"]:
        if not isinstance(row,dict) or set(row)!={"package","name","category"} or not all(isinstance(v,str) and v.strip() for v in row.values()):
            raise ValueError("Invalid source row")
        package,name,category=(row[k] for k in ("package","name","category"))
        if not PACKAGE.fullmatch(package) or len(package)>200 or len(name)>300 or len(category)>100 or package in rows:
            raise ValueError("Invalid or duplicate source row")
        rows[package]=Source(name,package,category,seed[package].publisher_page if package in seed else "")
    # Public snapshot is authoritative for store metadata; keep curated publisher links.
    for s in SEED:rows.setdefault(s.package,s)
    return tuple(rows.values())

SOURCES=load_snapshot()

def search(query="",category=""):
    query=query.strip().casefold()
    return tuple(s for s in SOURCES if (not category or s.category==category)
                 and query in (s.name+" "+s.package+" "+s.category).casefold())
