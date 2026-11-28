"""Public storefront metadata, separate from approved installable packages."""
from dataclasses import dataclass
import json
from pathlib import Path
import re
from decimal import Decimal, InvalidOperation
from .android import PACKAGE
from .android_sources import SOURCES as RUSTORE

PATH=Path(__file__).resolve().parent.parent/"catalog"/"popular.json"
CATEGORIES={
"6000":("Бизнес","BUSINESS"),"6001":("Погода","WEATHER"),"6002":("Инструменты","TOOLS"),
"6003":("Путешествия","TRAVEL_AND_LOCAL"),"6004":("Спорт","SPORTS"),"6005":("Социальные сети","SOCIAL"),
"6006":("Книги","BOOKS_AND_REFERENCE"),"6007":("Работа и продуктивность","PRODUCTIVITY"),
"6008":("Фото и видео","PHOTOGRAPHY"),"6009":("Новости","NEWS_AND_MAGAZINES"),
"6010":("Навигация","MAPS_AND_NAVIGATION"),"6011":("Музыка","MUSIC_AND_AUDIO"),
"6012":("Образ жизни","LIFESTYLE"),"6013":("Здоровье и фитнес","HEALTH_AND_FITNESS"),
"6014":("Игры","GAME"),"6015":("Финансы","FINANCE"),"6016":("Развлечения","ENTERTAINMENT"),
"6017":("Образование","EDUCATION"),"6018":("Книги","BOOKS_AND_REFERENCE"),
"6020":("Медицина","MEDICAL"),"6023":("Еда и напитки","FOOD_AND_DRINK"),
"6024":("Покупки","SHOPPING"),"6026":("Разработчикам",""),"6027":("Графика и дизайн","ART_AND_DESIGN"),
}
EXTRA_GOOGLE={"COMMUNICATION":"Общение","AUTO_AND_VEHICLES":"Авто","PARENTING":"Родителям","HOUSE_AND_HOME":"Дом","VIDEO_PLAYERS":"Видео","PERSONALIZATION":"Персонализация","EVENTS":"События","COMICS":"Комиксы"}
# Price observations from the official RuStore popularity lists, 2026-11-28.
RUSTORE_PAID=(
("ponasenkov.vitaly.promtestsnoads","Промышленная безопасность тест (без рекламы)","Образование","299"),
("com.autolauncher.motorcar","Car Launcher PRO","Навигация","1199"),
("com.elebah.ruofficepro","Офис 2026 Про","Инструменты","299"),
("com.mybedy.antiradar.pro","Антирадар ContraCam 4 Pro","Навигация","1690"),
("com.easy.apps.pdfreaderpro","PDF Reader (PRO)","Инструменты","860"),
("lv.mcprotector.mcpro24fps","mcpro24fps","Фото и видео","999"),
("com.Tu154Pilot.metrosim3d","Metro Simulator X","Игры","620"),
("com.xendex.beholder","Beholder","Игры","199"),
)
RUSTORE_CATEGORIES={"Все":"all","Финансы":"finance","Государственные":"state","Инструменты":"tools","Навигация":"transport","Покупки":"purchases","Общение":"social","Развлечения":"entertainment","Объявления":"adsandservices","Бизнес":"business","Здоровье и фитнес":"health","Путешествия":"travelling","Образование":"education","Книги":"books","Образ жизни":"lifestyle","Спорт":"sport","Новости":"news","Родителям":"parenting","Питомцы":"pets","Еда и напитки":"foodanddrink","Игры":"games/all"}
PRICING={"free","paid","unknown"}
LABELS={"free":"Бесплатная загрузка","paid":"Платная загрузка","unknown":"Цена не подтверждена"}
@dataclass(frozen=True)
class App:
    store:str
    app_id:str
    name:str
    category:str
    pricing:str
    amount:str=""
    currency:str=""
    rank:int=0
    source:str=""
    @property
    def platform(self):return "ios" if self.store=="apple" else "android"
    @property
    def url(self):
        if self.store=="apple":return "https://apps.apple.com/ru/app/id"+self.app_id
        if self.store=="rustore":return "https://www.rustore.ru/catalog/app/"+self.app_id
        return "https://play.google.com/store/apps/details?id="+self.app_id+"&hl=ru&gl=RU"

def load(path=PATH):
    rows={}
    for s in RUSTORE:
        rows[("rustore",s.package,s.category)]=App("rustore",s.package,s.name,s.category,"unknown",source="https://www.rustore.ru/catalog/")
    for pkg,name,category,amount in RUSTORE_PAID:
        rows[("rustore",pkg,category)]=App("rustore",pkg,name,category,"paid",amount,"RUB",source="https://www.rustore.ru/catalog/games/all/paid" if category=="Игры" else "https://www.rustore.ru/catalog/all/paid")
    path=Path(path)
    if not path.exists():return tuple(rows.values())
    if path.is_symlink() or path.stat().st_size>8*1024*1024:raise ValueError("Invalid catalog snapshot")
    data=json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema")!=1 or not isinstance(data.get("apps"),list) or len(data["apps"])>10000:raise ValueError("Invalid catalog snapshot")
    for item in data["apps"]:
        a=App(**item)
        if a.store not in ("apple","google") or not isinstance(a.app_id,str) or not (re.fullmatch(r"[0-9]{1,20}",a.app_id) if a.store=="apple" else PACKAGE.fullmatch(a.app_id)):raise ValueError("Invalid store identity")
        if not all(isinstance(v,str) and 0<len(v)<=300 and v.isprintable() for v in (a.name,a.category,a.source)) or a.pricing not in PRICING or type(a.rank) is not int or not 0<=a.rank<=100:raise ValueError("Invalid app metadata")
        if a.store=="apple" and not a.source.startswith("https://itunes.apple.com/ru/rss/"):raise ValueError("Invalid Apple source")
        if a.store=="google" and not a.source.startswith("https://play.google.com/store/apps/category/"):raise ValueError("Invalid Google source")
        if a.pricing=="unknown":
            if a.amount or a.currency:raise ValueError("Unknown price cannot have amount")
        else:
            try:price=Decimal(a.amount)
            except (InvalidOperation,TypeError):raise ValueError("Invalid price")
            if not price.is_finite() or price<0 or (a.pricing=="paid")!=(price>0) or (a.currency!="" and not re.fullmatch("[A-Z]{3}",a.currency)) or (a.pricing=="paid" and not a.currency):raise ValueError("Invalid price")
        rows[(a.store,a.app_id,a.category)]=a
    return tuple(rows.values())

def search(apps,query="",store="",category="",pricing=""):
    q=query.strip().casefold()
    return tuple(a for a in apps if (not store or a.store==store) and (not category or a.category==category) and (not pricing or a.pricing==pricing) and q in (a.name+" "+a.app_id+" "+a.category).casefold())

def rustore_chart(category,pricing):
    if category not in RUSTORE_CATEGORIES or pricing not in ("free","paid"):raise ValueError("Invalid chart")
    return "https://www.rustore.ru/catalog/"+RUSTORE_CATEGORIES[category]+"/"+pricing
