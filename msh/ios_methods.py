"""Versioned advisory rules, not an installation authorization or executor."""
from dataclasses import dataclass

REVIEWED = "2026-11-28"


@dataclass(frozen=True)
class Method:
    key: str
    title: str
    account: str
    scope: str
    guide: str
    url: str


METHODS = (
    Method("purchase", "Повторная загрузка из App Store", "Apple Account владельца",
           "Клиентские устройства", "Владелец открывает App Store → профиль → приложения и история покупок → свои приложения. Проверяет наличие загрузки. Наличие покупки не гарантирует повторную загрузку.",
           "https://support.apple.com/102417"),
    Method("library", "Архив приложений владельца", "Подтверждённое происхождение и право владельца",
           "Анализ локального IPA в Hub", "Проверить архив, метаданные и контрольную сумму. Архив не даёт права установки. Повторная загрузка App Store остаётся штатным способом Apple.",
           "https://support.apple.com/102417"),
    Method("configurator", "Apple Configurator", "Apple Account или управляемый аккаунт с лицензиями",
           "Лицензированные приложения", "Используйте штатное добавление приложений на Mac. Configurator не создаёт право установки удалённого приложения.",
           "https://support.apple.com/guide/apple-configurator-mac/cad4cd08c03/mac"),
    Method("development", "Development / Personal Team", "Аккаунт разработчика; Xcode и provisioning",
           "Собственная разработка и тестирование", "Бесплатный Personal Team имеет краткосрочные профили (7 дней). Не использовать для массового обслуживания покупателей.",
           "https://developer.apple.com/help/account/basics/about-your-developer-account"),
    Method("adhoc", "Ad Hoc", "Apple Developer Program ($99/год), сертификат и профиль",
           "Ограниченный круг разрешённых устройств", "Пакет правообладателя, зарегистрированное устройство, действующий профиль. До 100 устройств каждой категории за год членства. Не массовая установка чужих приложений.",
           "https://developer.apple.com/help/account/devices/devices-overview"),
    Method("enterprise", "Enterprise", "Apple Developer Enterprise Program ($299/год)",
           "Внутренние приложения организации для сотрудников", "Не подходит для установки приложений на личные телефоны розничных клиентов. Не покупать сертификаты у посредников.",
           "https://developer.apple.com/programs/enterprise/"),
    Method("testflight", "TestFlight", "Аккаунт издателя в Developer Program",
           "Бета-тестирование", "Только действующее приглашение или публичная ссылка издателя. Сборка доступна до 90 дней; это не постоянная коммерческая установка.",
           "https://developer.apple.com/help/app-store-connect/test-a-beta-version/testflight-overview/"),
    Method("managed", "Apple Business / MDM", "Организация, управление устройствами, лицензии",
           "Управляемые устройства и лицензированные приложения", "Согласованное управление организационными устройствами и лицензии. MDM не обходит подписи, права или ограничения App Store.",
           "https://support.apple.com/guide/deployment/content-distribution-methods-dep7cef2e0ea/web"),
    Method("marketplace", "Альтернативный магазин", "Аккаунт владельца и разрешённый магазин",
           "ЕС, Япония, Бразилия при соблюдении региональных условий", "Apple проверяет регион аккаунта, фактическое местонахождение и устройство. Нужна доступность конкретного приложения и одобрение издателя.",
           "https://support.apple.com/118110"),
    Method("web", "Web Distribution издателя", "Одобренный разработчик и зарегистрированный сайт",
           "ЕС, при выполнении условий Apple", "Установить только приложение, официально распространяемое издателем с его сайта. Не подменять регион и не переупаковывать чужой IPA.",
           "https://developer.apple.com/support/web-distribution-eu/"),
)


@dataclass(frozen=True)
class Context:
    purpose: str = "retail"
    region: str = "unknown"
    region_eligible: bool = False
    owner_entitled: bool = False
    publisher_authorized: bool = False
    managed_authorized: bool = False


@dataclass(frozen=True)
class Decision:
    method: Method
    status: str
    reason: str


def evaluate(context):
    """Conservative advisory: no status means verified installation."""
    if context.purpose not in ("retail", "testing", "internal") or context.region not in ("unknown", "ru", "eu", "jp", "br", "other"):
        raise ValueError("Unknown context")
    decisions = []
    for m in METHODS:
        status, reason = "review", "Нужна отдельная проверка права и доступности конкретного приложения."
        if m.key == "purchase":
            status, reason = "guide", "Проверить историю покупок на самом устройстве; доступность не подтверждена."
        elif m.key == "library":
            if not context.owner_entitled:
                status, reason = "review", "Пока не подтверждено право владельца на приложение."
            else:
                status, reason = "guide", "Проверить локальный архив в Hub; наличие права не гарантирует повторную установку."
        elif m.key in ("development", "adhoc"):
            if context.purpose != "testing":
                status, reason = "blocked", "Не используем как универсальную розничную услугу."
            elif context.publisher_authorized:
                status, reason = "guide", "Проверить подпись, профиль и регистрацию тестового устройства."
        elif m.key == "enterprise":
            if context.purpose != "internal":
                status, reason = "blocked", "Внутреннее распространение, не розничные клиенты."
        elif m.key == "managed":
            if context.purpose != "internal":
                status, reason = "blocked", "Не регистрируем личные клиентские телефоны в MDM магазина."
            elif context.managed_authorized:
                status, reason = "guide", "Проверить назначение лицензии и разрешённое управление."
        elif m.key == "testflight":
            if context.purpose != "testing":
                status, reason = "blocked", "Бета-тестирование, не постоянная установка."
            elif context.publisher_authorized:
                status, reason = "guide", "Проверить действующее приглашение издателя."
        elif m.key in ("marketplace","web"):
            supported = ("eu","jp","br") if m.key == "marketplace" else ("eu",)
            if context.region not in supported and context.region != "unknown":
                status, reason = "blocked", "Выбранный регион не поддерживается этим способом."
            elif context.region in supported and context.region_eligible and context.publisher_authorized:
                status, reason = "guide", "Проверить допуск Apple на устройстве и доступность приложения."
        decisions.append(Decision(m,status,reason))
    return tuple(decisions)
