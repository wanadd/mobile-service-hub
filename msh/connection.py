"""Beginner connection guidance and read-only USB readiness checks."""
from dataclasses import dataclass
import re
import shutil
import subprocess
import sys

from .devices import run

BRANDS = ("Apple — iPhone / iPad", "Samsung", "Xiaomi / Redmi / POCO",
          "Google Pixel", "Honor", "Huawei", "OPPO / Realme / OnePlus",
          "Vivo / iQOO", "Motorola", "Tecno / Infinix", "Другой Android / не знаю")
APPLE = BRANDS[0]

@dataclass(frozen=True)
class Step:
    title: str
    detail: str
    hint: str = ""

@dataclass(frozen=True)
class Status:
    code: str
    title: str
    detail: str
    local_id: str = ""
    model: str = ""


def steps(brand):
    cable = Step("Подключите кабель", "Разблокируйте телефон. Соедините его с компьютером кабелем, который поддерживает передачу данных.",
                 "Если телефон только заряжается, попробуйте другой кабель или USB-порт.")
    if brand == APPLE:
        return (cable,
                Step("Разрешите подключение", "На Mac, если появится запрос о подключении аксессуара, нажмите «Разрешить». На компьютере с Windows откройте Apple Devices, на Mac — Finder, если потребуется подтвердить доверие."),
                Step("Нажмите «Доверять»", "На iPhone или iPad появится вопрос «Доверять этому компьютеру?». Владелец должен нажать «Доверять» и сам ввести код-пароль телефона.",
                     "Не просите пароль Apple Account. Режим разработчика для обычного подключения не нужен."))
    if brand == "Samsung":
        path = "Настройки → Сведения о телефоне → Сведения о ПО → Номер сборки."
        toggle = "Вернитесь на главный экран настроек. Внизу откройте «Параметры разработчика»."
        item = "«Номер сборки»"
    elif brand == "Xiaomi / Redmi / POCO":
        path = "Настройки → О телефоне → версия ОС (HyperOS) или версия MIUI. Иногда сначала нужно открыть «Подробная информация и характеристики»."
        toggle = "Настройки → Расширенные настройки → Для разработчиков."
        item = "версию ОС / MIUI"
    elif brand == "Google Pixel":
        path = "Настройки → О телефоне → Номер сборки."
        toggle = "Настройки → Система → Для разработчиков."
        item = "«Номер сборки»"
    else:
        path = "Откройте «Настройки», затем «О телефоне». Найдите «Номер сборки» или «Версия». Если пункта нет, откройте сведения о ПО."
        toggle = "Вернитесь в настройки. В поиске введите «Для разработчиков» или «Параметры разработчика». На разных моделях названия могут отличаться."
        item = "номер сборки (или соответствующий пункт версии)"
    return (Step("Откройте настройки телефона", path, "Если раздел разработчика уже доступен, перейдите к шагу 3."),
            Step("Нажмите семь раз", "Быстро нажмите " + item + " семь раз. Если телефон попросит код разблокировки, его вводит владелец.",
                 "Должно появиться сообщение о включении режима разработчика."),
            Step("Включите отладку по USB", toggle + " Найдите «Отладка по USB» и включите её с согласия владельца.",
                 "Не включайте разблокировку загрузчика, беспроводную отладку или другие настройки."),
            cable,
            Step("Разрешите доступ с этого компьютера", "На экране телефона появится запрос «Разрешить отладку по USB?». Нажмите «Разрешить» или «ОК».",
                 "Не отмечайте «Всегда разрешать с этого компьютера» на общих рабочих местах без отдельного согласия. После обслуживания верните настройки доступа в исходное состояние."))


def wired_android(parts,*,platform=None,runner=None):
    """Never infer USB from a serial or a PnP interface count."""
    if parts[0].startswith("emulator-"):return False
    if any(p.startswith("usb:") and len(p)>4 for p in parts[2:]):return True
    if (platform or sys.platform)!="win32" or parts[1]!="device":return False
    try:
        path=(runner or run)(["adb","-s",parts[0],"get-devpath"])
        return bool(re.fullmatch(r"usb:[A-Za-z0-9_.:/\\-]{1,200}",path))
    except (OSError,subprocess.SubprocessError):return False

def probe(brand):
    """Only wired targets; distinguish absent tools, pending consent and readiness."""
    ios = brand == APPLE
    tools = ("idevice_id", "ideviceinfo") if ios else ("adb",)
    if any(not shutil.which(t) for t in tools):
        return Status("missing_tools", "На компьютере не хватает программы подключения",
                      "Обратитесь к администратору магазина. Не меняйте настройки телефона.")
    try:
        if ios:
            ids = [x for x in run(["idevice_id", "-l"]).splitlines()
                   if re.fullmatch(r"[A-Za-z0-9-]{8,80}", x)]
            if len(ids) > 1:
                return multiple()
            if not ids:
                return waiting(True)
            serial = ids[0]
            try:
                model = run(["ideviceinfo", "-u", serial, "-k", "ProductType"])
                version = run(["ideviceinfo", "-u", serial, "-k", "ProductVersion"])
            except (OSError, subprocess.SubprocessError):
                return Status("trust", "iPhone обнаружен, но доступ не подтверждён",
                              "Разблокируйте экран. Нажмите «Доверять», если появится запрос.")
            if not model or not version:
                return Status("trust", "Ожидаем разрешение на iPhone", "Проверьте экран телефона.")
            return Status("ready", "Телефон подключён", "Доступ подтверждён. Можно продолжать.",
                          serial, model[:100] + " · iOS " + version[:40])
        devices = []
        for line in run(["adb", "devices", "-l"]).splitlines():
            parts = line.split()
            if len(parts) < 2 or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", parts[0]):
                continue
            # Never mistake an emulator or a wireless ADB endpoint for a USB device.
            if not wired_android(parts):
                continue
            devices.append(parts)
        if len(devices) > 1:
            return multiple()
        if not devices:
            return waiting(False)
        serial, state, *metadata = devices[0]
        if state == "unauthorized":
            return Status("authorize", "Телефон найден. Нужно разрешение",
                          "Разблокируйте экран и нажмите «Разрешить отладку по USB».")
        if state != "device":
            return Status("offline", "Телефон пока не готов",
                          "Отключите кабель, разблокируйте телефон и подключите снова.")
        model = next((x[6:].replace("_", " ") for x in metadata if x.startswith("model:")), "Android")
        return Status("ready", "Телефон подключён", "Доступ подтверждён. Можно продолжать.",
                      serial, model[:100])
    except (OSError, subprocess.SubprocessError):
        return Status("error", "Не удалось проверить подключение",
                      "Проверьте кабель и повторите попытку. Если не помогло, позовите администратора.")


def waiting(ios):
    return Status("waiting", "Ожидаем телефон", "Разблокируйте экран, проверьте кабель"
                  + (" и запрос доверия." if ios else " и включите отладку по USB по инструкции."))


def multiple():
    return Status("multiple", "Подключено несколько устройств",
                  "Оставьте только телефон, с которым хотите работать, чтобы не перепутать устройства.")


def can_finish(status, last_step, confirmed):
    return status.code == "ready" and bool(status.local_id) and last_step and confirmed
