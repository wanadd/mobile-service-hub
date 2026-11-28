"""Curated public store references; never authorizes a binary or installation."""
from dataclasses import dataclass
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

SOURCES=(
    Source("СберБанк Онлайн","ru.sberbankmobile","Финансы","https://www.sberbank.ru/ru/person/sberbank-online"),
    Source("ВТБ Онлайн","ru.vtb24.mobilebanking.android","Финансы","https://www.vtb.ru/personal/online-servisy/vtb-online/"),
    Source("Т-Банк","com.idamob.tinkoff.android","Финансы"),
    Source("Альфа-Банк","ru.alfabank.mobile.android","Финансы"),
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

def search(query="",category=""):
    query=query.strip().casefold()
    return tuple(s for s in SOURCES if (not category or s.category==category)
                 and query in (s.name+" "+s.package+" "+s.category).casefold())
