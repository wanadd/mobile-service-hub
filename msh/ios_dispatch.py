"""Hub-owned dispatch. No proprietary recovery tool dependency.

Store purchases remain an Apple-controlled manual route. A library record
is historical metadata, not authorization to install a Store package.
"""
from dataclasses import dataclass
from pathlib import Path
import sys
from .ipa import IPAError
from .ios_executor import execute as adhoc

CONFIGURATOR=Path("/Applications/Apple Configurator.app")

@dataclass(frozen=True)
class Route:
    method: str
    mode: str
    reason: str

def route(package, *, platform=sys.platform, test_policy=None,
          configurator=CONFIGURATOR, commercial=False):
    if package.method=="purchase":
        return Route("purchase","manual","Проверить покупки App Store на устройстве владельца.")
    if package.method=="configurator":
        available=platform=="darwin" and configurator.is_dir()
        return Route("configurator","manual" if available else "missing",
                     "Штатный способ Apple; не является зависимостью Hub." if available else
                     "Apple Configurator не обнаружен. Hub не требует его для собственного тестового исполнителя.")
    if package.method=="library":
        return Route("library","manual",
                     "Архив владельца можно проверить в Hub. Установка приложения App Store из архива не поддерживается; проверьте повторную загрузку через Apple или официальный канал издателя.")
    if package.method=="adhoc_test":
        return Route("adhoc_test","executor" if platform=="darwin" and test_policy and not commercial else "blocked",
                     "Собственный исполнитель Hub для разрешённого теста правообладателя на зарегистрированном устройстве.")
    raise IPAError("Unknown installation method")

def execute(package,local_id,os_version,product,verify,*,owner_confirmed=False,
            authorization=False,commercial=False,backend="cli",**kwargs):
    if commercial:raise IPAError("iOS execution is not a billed service")
    if package.method!="adhoc_test":raise IPAError("Manual route only")
    if backend=="native":
        from .ios_native_worker import invoke
        verify()
        result=invoke(package,local_id,owner_confirmed=owner_confirmed,authorized_test=authorization,**kwargs)
        verify()
        return result
    if backend!="cli":raise IPAError("Unknown transport")
    return adhoc(package,local_id,os_version,product,verify,
                 owner_confirmed=owner_confirmed,authorized_test=authorization,**kwargs)
