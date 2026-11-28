"""Session-bound local service operations. No billing or telemetry."""
from dataclasses import dataclass
import sys
from .android import Android, AndroidError
from .android_media import SharedStorage
from .connection import APPLE, probe
from .batch import prepare, copy_batch
from .import_batch import prepare_import, import_batch
from .contacts import load as load_contacts, save as save_contacts
from .migration import transfer, check_ios_handoff, verify_ios_presence
from .app_catalog import CATALOG_PATH, load_catalog, approved_selection, preflight, install_batch
from .ios import IOS, IOSError
from .ipa import inspect as inspect_ipa, IPAError
from .ios_install import load_packages, check_queue, reconcile, user_inventory
from .ios_dispatch import execute as dispatch_ios
from .ios_compat import observe, observations
from .ios_package_manager import assess as assess_ios,import_approved,vault_for
from .ios_install_monitor import pending_staging
from .ios_media import AFC, scan as ios_scan, copy as ios_copy, MediaError
from .ios_backup import encryption, create as create_backup, check_local, catalog as backup_catalog, BackupError
from .contact_migration import prepare as prepare_contacts, verified_book, compare as compare_contacts
from .formats import classify, convert


class ConnectionLost(RuntimeError):
    pass


class ServiceUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ServiceSession:
    brand: str
    local_id: str

    def verify(self, checker):
        status = checker(self.brand)
        if status.code != "ready" or status.local_id != self.local_id:
            raise ConnectionLost("Connection must be confirmed again")

    def run(self, action, args, *, checker=probe, android_factory=Android,
            storage_factory=SharedStorage, ios_factory=IOS):
        if sys.platform=="win32" and action in ("ipa_inspect","ios_media_scan","ios_media_copy","ios_target_scan","ios_target_presence"):
            raise ServiceUnavailable("This adapter requires macOS")
        if sys.platform=="win32" and action=="format_convert":
            from pathlib import Path
            from .formats import IMAGES
            if Path(args[0]).suffix.lower() in IMAGES:
                raise ServiceUnavailable("Image conversion requires macOS")
        if action in ("format_check","format_convert"):
            self.verify(checker)
            if args[-1] is not True:
                raise ValueError("Consent required")
            if action=="format_check":
                paths,target,_=args
                if not paths or len(paths)>1000:
                    raise ValueError("Selection limit")
                result=tuple((str(p),classify(p,target)) for p in paths)
            else:
                source,destination,_=args
                result=convert(source,destination,owner_confirmed=True)
            self.verify(checker)
            return result
        if action in ("contacts_prepare","contacts_handoff_check","contacts_compare"):
            self.verify(checker)
            if action=="contacts_prepare":
                book,path,target,clean,consent=args
                result=prepare_contacts(book,path,self.local_id,self.brand,target,owner_confirmed=consent,remove_exact=clean)
            elif action=="contacts_handoff_check":
                package,consent=args
                result=len(verified_book(package,self.brand,self.local_id,owner_confirmed=consent).cards)
            else:
                package,path,consent=args
                result=compare_contacts(package,path,self.brand,self.local_id,owner_confirmed=consent)
            self.verify(checker)
            return result
        if action in ("contacts_load", "contacts_save"):
            self.verify(checker)
            if action == "contacts_load":
                path, consent = args
                result = load_contacts(path, owner_confirmed=consent is True)
            else:
                book, path, remove_exact, consent = args
                result = save_contacts(book, path, owner_confirmed=consent is True,
                                       remove_exact=remove_exact is True)
            self.verify(checker)
            return result
        if self.brand == APPLE:
            if action=="distribution_observe_local":
                from .ios_compat import Observation,STATES
                from .ios_install import inventory
                from .ios import PRODUCT,VERSION
                from .distribution_client import validate
                from datetime import datetime,timezone
                row,status,consent=args
                validate({"schema":1,"releases":[row]})
                if consent is not True or row["platform"]!="ios" or status not in STATES:
                    raise IPAError("Observation consent required")
                self.verify(checker)
                device=ios_factory(self.local_id)
                product=device.key("ProductType",required=True);ios=device.key("ProductVersion",required=True)
                if not PRODUCT.fullmatch(product) or not VERSION.fullmatch(ios) or inventory(self.local_id,row["app"])!=(row["version"],row["build"]):
                    raise IPAError("Exact version unavailable")
                self.verify(checker)
                return Observation(row["app"],row["version"],row["build"],product,ios,row["method"],status,datetime.now(timezone.utc).isoformat(timespec="seconds"))
            if action=="ios_test_install":
                package,consent,authorization,backend,*monitor=args
                if package.method!="adhoc_test":
                    raise IPAError("Wrong route")
                self.verify(checker)
                device=ios_factory(self.local_id)
                return dispatch_ios(package,self.local_id,device.key("ProductVersion",required=True),
                    device.key("ProductType",required=True),lambda:self.verify(checker),
                    owner_confirmed=consent,authorization=authorization,backend=backend,
                    progress=monitor[0] if monitor else None)
            if action=="ios_package_assess":
                selected,consent=args
                device=ios_factory(self.local_id)
                return assess_ios(selected,self.local_id,device.key("ProductVersion",required=True),
                    device.key("ProductType",required=True),lambda:self.verify(checker),owner_confirmed=consent)
            if action=="ios_package_import":
                package,source,consent=args
                if consent is not True or package not in load_packages():
                    raise IPAError("Approved entry and consent required")
                self.verify(checker)
                import_approved(source,vault_for(package,create=True),package,owner_confirmed=True)
                self.verify(checker)
                return package
            if action=="ios_staging_status":
                self.verify(checker)
                rows=pending_staging(self.local_id)
                self.verify(checker)
                return rows
            if action in ("ios_compat_list","ios_compat_record"):
                package=args[0]
                if package not in load_packages():
                    raise IPAError("Catalog changed")
                self.verify(checker)
                if action=="ios_compat_list":
                    return observations(package)
                _,status,consent=args
                device=ios_factory(self.local_id)
                return observe(package,self.local_id,device.key("ProductType",required=True),
                    device.key("ProductVersion",required=True),lambda:self.verify(checker),
                    status,owner_confirmed=consent)
            if action in ("ios_target_scan","ios_target_presence"):
                package=args[0]
                if args[-1] is not True or package.source_platform!="ios" or package.target_platform!="ios":
                    raise AndroidError("Owner consent and iOS media route required")
                package.check_target(self.brand,self.local_id)
                self.verify(checker)
                callback=lambda: self.verify(checker)
                with AFC(self.local_id) as afc:
                    if action=="ios_target_scan":
                        return ios_scan(afc,callback,owner_confirmed=True)
                    _,candidates,job,_=args
                    return verify_ios_presence(package,self.brand,self.local_id,afc,candidates,job,callback,owner_confirmed=True)
            if action=="ios_migration_check":
                package,job,consent=args
                return check_ios_handoff(package,self.brand,self.local_id,job,
                    lambda: self.verify(checker),owner_confirmed=consent is True)
            if action in ("ios_backup_status","ios_backup_create","ios_backup_catalog","ios_backup_verify"):
                self.verify(checker)
                if args[-1] is not True:
                    raise BackupError("Owner consent required")
                device=ios_factory(self.local_id)
                if action=="ios_backup_status":
                    result=encryption(device)
                elif action=="ios_backup_create":
                    directory,job,consent=args
                    return create_backup(device,directory,job,lambda: self.verify(checker),owner_confirmed=True)
                elif action=="ios_backup_catalog":
                    directory,consent=args
                    result=backup_catalog(directory,self.local_id,owner_confirmed=True)
                else:
                    root,job,consent=args
                    result=check_local(root,owner_confirmed=True,cancel=job.cancel,local_id=self.local_id)
                self.verify(checker)
                return result
            if action in ("ios_media_scan","ios_media_copy","ios_inventory"):
                self.verify(checker)
                callback=lambda: self.verify(checker)
                if action=="ios_inventory":
                    consent,=args
                    result=user_inventory(self.local_id,owner_confirmed=consent is True)
                    callback()
                    return result
                if args[-1] is not True:
                    raise MediaError("Owner consent required")
                with AFC(self.local_id) as afc:
                    if action=="ios_media_scan":
                        return ios_scan(afc,callback,owner_confirmed=True)
                    entries,directory,job,consent=args
                    return ios_copy(afc,entries,directory,job,callback,owner_confirmed=True)
            if action in ("ios_queue_catalog", "ios_queue_check", "ios_queue_verify"):
                self.verify(checker)
                available = load_packages()
                if action == "ios_queue_catalog":
                    return available
                items, consent = args
                selected = tuple(r.package for r in items) if action == "ios_queue_verify" else items
                if any(p not in available for p in selected):
                    raise IPAError("Manifest selection changed")
                callback = lambda: self.verify(checker)
                if action == "ios_queue_check":
                    return check_queue(items, self.local_id, callback, owner_confirmed=consent is True)
                return reconcile(items, self.local_id, callback, owner_confirmed=consent is True)
            if action == "ipa_inspect":
                path, digest, bundle, consent = args
                if consent is not True:
                    raise IPAError("Consent required")
                self.verify(checker)
                device = ios_factory(self.local_id)
                version = device.key("ProductVersion", required=True)
                product = device.key("ProductType", required=True)
                result = inspect_ipa(path, self.local_id, version, product,
                                     expected_sha256=digest, expected_bundle=bundle,
                                     owner_confirmed=True)
                self.verify(checker)
                return result
            if action == "diagnostics":
                self.verify(checker)
                try:
                    result = ios_factory(self.local_id).diagnostics()
                except (IOSError, OSError):
                    self.verify(checker)
                    raise
                self.verify(checker)
                return result
            raise ServiceUnavailable("iOS services are not enabled")
        if action not in ("diagnostics", "roots", "files", "export", "batch_plan", "batch_copy",
                          "import_plan", "import_copy", "migration_copy",
                          "apps_catalog", "apps_check", "apps_install"):
            raise ServiceUnavailable("Unsupported service")
        self.verify(checker)
        device = android_factory(self.local_id)
        if action == "apps_catalog":
            result = load_catalog(CATALOG_PATH)
            self.verify(checker)
            return result
        if action == "apps_check":
            apps, = args
            approved_selection(apps)
            return preflight(device, apps, lambda: self.verify(checker))
        if action == "apps_install":
            apps, job, consent = args
            approved_selection(apps)
            return install_batch(device, apps, job, lambda: self.verify(checker),
                                 owner_confirmed=consent is True)
        storage = storage_factory(device)
        if action == "migration_copy":
            package, job, consent = args
            return transfer(package, self.brand, self.local_id, storage, job,
                            lambda: self.verify(checker), owner_confirmed=consent is True)
        if action == "batch_copy":
            plan, directory, job, consent, retry_root = args
            return copy_batch(storage, plan, directory, job, lambda: self.verify(checker),
                              owner_confirmed=consent is True, retry_root=retry_root)
        if action == "import_copy":
            plan, category, job, consent = args
            return import_batch(storage, plan, category, job, lambda: self.verify(checker),
                                owner_confirmed=consent is True)
        try:
            if action == "diagnostics":
                result = {"device": device.info(), **storage.diagnostics()}
            elif action == "roots":
                result = storage.roots()
            elif action == "files":
                path, consent = args
                result = storage.list_files(path, owner_confirmed=consent is True)
            elif action == "batch_plan":
                selections, consent = args
                result = prepare(storage, selections, lambda: self.verify(checker),
                                 owner_confirmed=consent is True)
            elif action == "import_plan":
                paths, consent = args
                result = prepare_import(paths, owner_confirmed=consent is True)
            else:
                path, destination, consent = args
                result = storage.export(path, destination, owner_confirmed=consent is True)
        except (AndroidError, OSError):
            self.verify(checker)
            raise
        self.verify(checker)
        return result


def friendly_error(exc, action):
    if action.startswith("distribution_") and not isinstance(exc,ConnectionLost):
        return "Центральный каталог: запрос не подтверждён. Проверьте доступ организации, сервер и целостность пакета; не повторяйте установку."
    if action.startswith("ios_package_") and not isinstance(exc,ConnectionLost):
        return "Не удалось проверить или добавить IPA. Проверьте утверждённую запись, защищённое хранилище, контрольную сумму и согласие владельца."
    if action=="ios_test_install" and not isinstance(exc,ConnectionLost):
        return "Тестовая установка не подтверждена. Проверьте разрешённый пакет, профиль, доверенную конфигурацию и состояние телефона. Не повторяйте установку без сверки."
    if action.startswith("ios_compat_") and not isinstance(exc,ConnectionLost):
        return "Не удалось прочитать или сохранить наблюдение. Проверьте точную версию и доступ к локальному журналу."
    if action in ("format_check","format_convert") and not isinstance(exc,ConnectionLost):
        return "Не удалось проверить формат или создать новую копию. Проверьте файл, свободное место и инструменты. Исходник не изменяется."
    if action in ("ios_target_scan","ios_target_presence") and not isinstance(exc,ConnectionLost):
        return "Не удалось проверить файлы на целевом iPhone. Проверьте доверие, кабель и разрешение владельца."
    if action=="ios_migration_check" and not isinstance(exc,ConnectionLost):
        return "Не удалось проверить промежуточную копию. Проверьте защищённую папку и подключение iPhone. Не начинайте импорт."
    if action.startswith("ios_backup_") and not isinstance(exc, ConnectionLost):
        if "Encryption" in str(exc):
            return "Шифрование не подтверждено. Включите его штатно в Finder или Apple Devices и повторите проверку."
        if "space" in str(exc):
            return "Недостаточно свободного места для резервной копии."
        if "Cancelled" in str(exc):
            return "Проверка остановлена. Резервная копия не изменена."
        return "Результат резервного копирования не подтверждён. Проверьте подключение и выбранную папку."
    if action in ("ios_media_scan","ios_media_copy","ios_inventory") and not isinstance(exc, ConnectionLost):
        if "space" in str(exc):
            return "Недостаточно места на компьютере. Выберите другой диск или меньше файлов."
        if "limit" in str(exc):
            return "Слишком много файлов для одной операции. Используйте штатный экспорт фотографий."
        return "Не удалось прочитать данные iPhone. Разблокируйте устройство, проверьте доверие и кабель."
    if action.startswith("ios_queue_") and not isinstance(exc, ConnectionLost):
        return "Не удалось проверить список приложений. Проверьте подключение и обратитесь к администратору. Не повторяйте установку автоматически."
    if action == "ipa_inspect" and not isinstance(exc, ConnectionLost):
        if "SHA-256" in str(exc):
            return "Контрольная сумма не совпала. Не используйте этот пакет."
        if "space" in str(exc):
            return "Недостаточно места на компьютере для проверки IPA."
        return "Не удалось прочитать IPA. Проверьте файл и обратитесь к администратору."
    if action.startswith("apps_"):
        return "Не удалось проверить каталог или установку. Проверьте подключение; если ошибка повторяется, обратитесь к администратору."
    if action == "screen_start":
        if "Missing screen tools" in str(exc):
            return "Не установлена программа просмотра экрана. Обратитесь к администратору."
        return "Не удалось открыть экран. Проверьте кабель и разрешение USB, затем повторите."
    if isinstance(exc, ConnectionLost):
        return ("Телефон отключён или изменился. Подключите его заново. "
                + ("Если шло копирование, сначала проверьте папку назначения." if action in ("export", "batch_copy", "import_copy") else ""))
    if action in ("contacts_load", "contacts_save","contacts_prepare","contacts_handoff_check","contacts_compare"):
        if "exists" in str(exc) or isinstance(exc, FileExistsError):
            return "Файл уже существует. Выберите другое имя, исходник не изменён."
        if "limit" in str(exc):
            return "Файл слишком большой. Разделите телефонную книгу на несколько VCF."
        return "Не удалось прочитать или сохранить VCF. Проверьте формат файла и доступ к папке."
    if action in ("import_plan", "import_copy", "migration_copy"):
        if "Backup" in str(exc):
            return "Промежуточная копия изменилась или недоступна. Проверьте сохранённую папку."
        if "space on phone" in str(exc):
            return "На телефоне недостаточно памяти. Освободите место или выберите меньше файлов."
        if "local staging space" in str(exc):
            return "На компьютере недостаточно места для проверки файла."
        if "limit" in str(exc):
            return "Слишком много файлов или папок. Выберите меньшую группу."
        if "filename" in str(exc) or "Symbolic links" in str(exc):
            return "Есть несовместимые имена или ссылки. Выберите обычные файлы с уникальными именами."
        return "Не удалось завершить перенос. Проверьте подключение и выбранные файлы."
    if action in ("batch_plan", "batch_copy"):
        if "free space" in str(exc):
            return "Недостаточно места на компьютере. Выберите другой диск."
        if "limit" in str(exc):
            return "Слишком много файлов или вложенных папок. Выберите меньшую группу."
        if "Filename" in str(exc) or "Conflicting filenames" in str(exc):
            return "В выбранных файлах есть несовместимые или совпадающие имена. Выберите меньшую группу."
        return "Не удалось подготовить или скопировать пакет. Проверьте подключение и выбранную папку."
    if action == "export" and ("already exists" in str(exc) or isinstance(exc, FileExistsError)):
        return "Файл с таким именем уже есть. Выберите другое имя или папку."
    if action == "export" and ("checksum" in str(exc) or "File changed" in str(exc)):
        return "Не удалось подтвердить целостность копии. Проверьте кабель и файл на телефоне."
    if action == "export":
        return "Копирование не подтверждено. Проверьте кабель, свободное место и выбранную папку."
    return "Не удалось получить данные. Разблокируйте телефон и попробуйте снова."
