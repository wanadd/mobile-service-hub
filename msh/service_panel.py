"""Plain-language service selection and local batch copying UI."""
from pathlib import Path, PurePosixPath
from .ios_dispatch import route as ios_route
import sys
import os
from queue import Empty,SimpleQueue
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QStackedWidget, QCheckBox, QComboBox, QListWidget,
                               QListWidgetItem, QFileDialog, QMessageBox, QProgressBar,
                               QAbstractItemView, QLineEdit)
from .android_media import BASE
from .connection import APPLE
from .batch import Job, Report
from .import_batch import TARGETS
from .contacts import phone_key

FOLDERS = {"DCIM": "Фото и видео с камеры", "Pictures": "Изображения",
           "Movies": "Видео", "Download": "Загрузки", "Music": "Музыка",
           "Documents": "Документы"}


def label(text="", name=""):
    item = QLabel(text)
    item.setWordWrap(True)
    item.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        item.setObjectName(name)
    return item


def button(text, callback, primary=False):
    item = QPushButton(text)
    if primary:
        item.setObjectName("primary")
    item.clicked.connect(callback)
    return item


def gb(value):
    return f"{value / 1_000_000_000:.1f}".replace(".", ",") + " ГБ"


def size_text(value):
    if value >= 1_000_000_000:
        return gb(value)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f} МБ"
    if value >= 1000:
        return f"{value / 1000:.1f} КБ"
    return f"{value} Б"


class ServicePanel(QWidget):
    def __init__(self, submit, switch_phone=None, stop_screen=None):
        super().__init__()
        self.submit = submit
        self.switch_phone = switch_phone
        self.stop_screen = stop_screen
        self.screen_running = False
        self.brand = None
        self.busy = False
        self.path = None
        self.request_path = None
        self.destination = None
        self.billing_enabled=False
        self.billing_account=None
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(12)
        self.device = label("", "muted")
        self.layout.addWidget(self.device)
        self.notice = label("", "muted")
        self.layout.addWidget(self.notice)
        self.billing_notice=label("Автономный режим: коммерческий учёт отключён.","muted")
        self.layout.addWidget(self.billing_notice)
        self.billing_refresh=button("Коммерческий учёт: обновить тарифы и историю",self.refresh_billing)
        self.layout.addWidget(self.billing_refresh)
        self.billing_reconcile=button("Сверить незавершённый запрос",self.reconcile_billing)
        self.layout.addWidget(self.billing_reconcile)
        self.billing_details=label("","muted")
        self.layout.addWidget(self.billing_details)
        self.billing_history=QListWidget()
        self.billing_history.setMaximumHeight(180)
        self.layout.addWidget(self.billing_history)
        self.billing_toggle=button("Показать / скрыть историю",self.toggle_billing_history)
        self.layout.addWidget(self.billing_toggle)
        self.distribution_open=button("Центральный каталог приложений",self.open_distribution)
        self.layout.addWidget(self.distribution_open)
        self.billing_history.hide()
        self.stack = QStackedWidget()
        self.layout.addWidget(self.stack)

        home = QWidget()
        box = QVBoxLayout(home)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Что хотите сделать?", "stepTitle"))
        self.diagnostics = button("Проверить состояние телефона", self.open_diagnostics, True)
        self.files = button("Скопировать фото, видео или файлы", self.open_files)
        box.addWidget(self.diagnostics)
        box.addWidget(self.files)
        self.migrate = button("Перенести файлы на новый Android", self.open_migration)
        self.to_iphone = button("Перенести данные Android на iPhone", self.open_to_iphone)
        box.addWidget(self.migrate)
        box.addWidget(self.to_iphone)
        self.import_files = button("Добавить файлы на телефон", self.open_import)
        box.addWidget(self.import_files)
        self.contacts = button("Перенести или проверить контакты", self.open_contacts)
        box.addWidget(self.contacts)
        self.universal_migration=button("Мастер переноса данных",self.open_universal_migration,True)
        box.addWidget(self.universal_migration)
        self.format_button=button("Проверить форматы и конвертировать файлы",self.open_formats)
        box.addWidget(self.format_button)
        self.screen = button("Показать экран телефона на компьютере", self.open_screen)
        box.addWidget(self.screen)
        self.apps = button("Установить приложения Android", self.open_apps)
        box.addWidget(self.apps)
        self.ios_methods = button("Как установить приложение на iPhone?", self.open_ios_methods)
        box.addWidget(self.ios_methods)
        self.removed_apps = button("Каталог приложений iPhone", self.open_removed_apps)
        box.addWidget(self.removed_apps)
        self.ipa_button = button("Проверить установочный файл IPA", self.open_ipa)
        box.addWidget(self.ipa_button)
        self.ios_queue = button("Восстановить приложения iPhone", self.open_ios_queue)
        box.addWidget(self.ios_queue)
        self.ios_media = button("Скопировать фото и видео iPhone", self.open_ios_media)
        box.addWidget(self.ios_media)
        self.ios_migrate = button("Перенести фото и видео с iPhone на Android", self.open_ios_migration)
        box.addWidget(self.ios_migrate)
        self.ios_to_ios = button("Перенести данные на другой iPhone", self.open_ios_to_ios)
        box.addWidget(self.ios_to_ios)
        self.ios_inventory = button("Посмотреть приложения iPhone", self.open_ios_inventory)
        box.addWidget(self.ios_inventory)
        self.ios_backup = button("Резервная копия iPhone", self.open_ios_backup)
        box.addWidget(self.ios_backup)
        self.unavailable = label("Полный перенос на новый телефон — в разработке.", "muted")
        box.addWidget(self.unavailable)
        box.addStretch()
        self.stack.addWidget(home)

        diagnostic = QWidget()
        box = QVBoxLayout(diagnostic)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Состояние телефона", "stepTitle"))
        self.diag_model = label("")
        self.diag_battery = label("")
        self.diag_memory = label("")
        self.diag_bar = QProgressBar()
        self.diag_bar.setRange(0, 100)
        self.diag_bar.setTextVisible(False)
        self.diag_packages = label("")
        for widget in (self.diag_model, self.diag_battery, self.diag_memory,
                       self.diag_bar, self.diag_packages):
            box.addWidget(widget)
        self.diag_hint = label("Заряд батареи — не показатель её износа. Память показана для доступного раздела.", "muted")
        box.addWidget(self.diag_hint)
        box.addWidget(button("Обновить данные", self.open_diagnostics))
        box.addWidget(button("К списку услуг", self.home))
        box.addStretch()
        self.stack.addWidget(diagnostic)

        files = QWidget()
        box = QVBoxLayout(files)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Копирование файлов", "stepTitle"))
        box.addWidget(label("Выберите папку, отметьте нужные файлы или скопируйте папку целиком. Оригиналы останутся на телефоне.", "muted"))
        self.consent = QCheckBox("Владелец разрешил просмотр файлов")
        self.consent.toggled.connect(self.controls)
        box.addWidget(self.consent)
        self.folders = QComboBox()
        self.folders.setAccessibleName("Папки телефона")
        self.folders.addItem("Сначала подтвердите разрешение")
        box.addWidget(self.folders)
        self.open_folder = button("Открыть выбранную папку", self.root_clicked)
        box.addWidget(self.open_folder)
        self.location = label("", "muted")
        box.addWidget(self.location)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.list.setAccessibleName("Файлы и папки телефона")
        self.list.setMinimumHeight(145)
        self.list.currentItemChanged.connect(lambda *_: self.controls())
        self.list.itemSelectionChanged.connect(self.controls)
        self.list.itemDoubleClicked.connect(lambda *_: self.select_item())
        box.addWidget(self.list)
        self.up = button("На папку выше", self.go_up)
        self.select = button("Открыть / скопировать", self.select_item, True)
        row = QHBoxLayout()
        row.addWidget(self.up)
        row.addWidget(self.select, 1)
        box.addLayout(row)
        self.mark_all = button("Выбрать все в списке", self.list.selectAll)
        self.batch_selected = button("Скопировать выбранное", self.plan_selected, True)
        self.batch_folder = button("Скопировать папку целиком", self.plan_folder)
        self.batch_all_roots = button("Скопировать все доступные категории", self.plan_all_roots)
        box.addWidget(self.mark_all)
        box.addWidget(self.batch_selected)
        box.addWidget(self.batch_folder)
        box.addWidget(self.batch_all_roots)
        box.addWidget(label("Копия сохраняется только в выбранное место на компьютере. Используйте защищённую папку; файл не шифруется этой программой.", "muted"))
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(files)

        batch = QWidget()
        box = QVBoxLayout(batch)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Пакетное копирование", "stepTitle"))
        self.batch_summary = label("")
        self.batch_destination = label("", "muted")
        self.batch_results = QListWidget()
        self.batch_results.setAccessibleName("Результаты копирования")
        self.batch_results.setMinimumHeight(140)
        self.batch_start = button("Выбрать место сохранения и начать", self.start_batch, True)
        self.batch_retry = button("Повторить только оставшиеся файлы", self.retry_batch)
        self.migration_next = button("Подключить новый Android и перенести копию", self.switch_for_migration, True)
        self.migration_ios_next = button("Подключить настроенный iPhone",self.switch_to_iphone)
        for widget in (self.batch_summary, self.batch_destination, self.batch_results,
                       self.batch_start, self.batch_retry, self.migration_next,self.migration_ios_next):
            box.addWidget(widget)
        box.addWidget(button("Вернуться к выбору файлов", self.open_files))
        self.stack.addWidget(batch)

        incoming = QWidget()
        box = QVBoxLayout(incoming)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Добавить файлы на телефон", "stepTitle"))
        box.addWidget(label("Выберите фото, видео, документы или папку на компьютере. "
                            "Создадим отдельную папку на телефоне. Исходники не удаляются.", "muted"))
        self.import_consent = QCheckBox("Владелец разрешил использовать эти файлы")
        box.addWidget(self.import_consent)
        self.import_choose = button("Выбрать файлы на компьютере", self.choose_import_files)
        self.import_folder = button("Выбрать целую папку", self.choose_import_folder)
        box.addWidget(self.import_choose)
        box.addWidget(self.import_folder)
        self.import_summary = label("")
        box.addWidget(self.import_summary)
        self.import_list = QListWidget()
        self.import_list.setAccessibleName("Файлы для переноса и результаты")
        self.import_list.setMinimumHeight(140)
        box.addWidget(self.import_list)
        box.addWidget(label("Куда добавить файлы?"))
        self.import_target = QComboBox()
        self.import_target.setAccessibleName("Папка назначения на телефоне")
        for target in TARGETS:
            self.import_target.addItem(FOLDERS[target], target)
        box.addWidget(self.import_target)
        self.import_start = button("Перенести на телефон", self.start_import, True)
        box.addWidget(self.import_start)
        self.import_location = label("", "muted")
        box.addWidget(self.import_location)
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(incoming)
        contacts = QWidget()
        box = QVBoxLayout(contacts)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Телефонная книга", "stepTitle"))
        self.contacts_guide = label("", "muted")
        box.addWidget(self.contacts_guide)
        self.contacts_consent = QCheckBox("Владелец разрешил обработать телефонную книгу")
        box.addWidget(self.contacts_consent)
        self.contacts_choose = button("Открыть файл контактов (.vcf)", self.choose_contacts)
        box.addWidget(self.contacts_choose)
        self.contacts_summary = label("")
        box.addWidget(self.contacts_summary)
        self.contacts_search = QLineEdit()
        self.contacts_search.setPlaceholderText("Поиск по имени, номеру или почте")
        self.contacts_search.setAccessibleName("Поиск контактов")
        box.addWidget(self.contacts_search)
        self.contacts_filter = QComboBox()
        self.contacts_filter.addItems(["Все контакты", "Возможные дубликаты", "Точные копии"])
        box.addWidget(self.contacts_filter)
        self.contacts_list = QListWidget()
        self.contacts_list.setAccessibleName("Контакты из файла")
        self.contacts_list.setMinimumHeight(160)
        box.addWidget(self.contacts_list)
        self.contacts_save = button("Сохранить новую копию VCF", self.save_contacts_file, True)
        self.contacts_clean = button("Сохранить без точных копий", self.save_clean_contacts)
        box.addWidget(self.contacts_save)
        box.addWidget(self.contacts_clean)
        self.contact_destination=QComboBox()
        self.contact_destination.addItem("Новый Android","android")
        self.contact_destination.addItem("Новый iPhone","ios")
        box.addWidget(self.contact_destination)
        self.contact_prepare=button("Подготовить VCF для другого телефона",self.prepare_contact_transfer)
        self.contact_switch=button("Подключить целевой телефон",self.switch_contact_transfer,True)
        box.addWidget(self.contact_prepare)
        box.addWidget(self.contact_switch)
        self.contact_package=None
        box.addWidget(label("Совпадение номера не означает, что это один человек. "
                            "Различающиеся карточки не объединяются автоматически. "
                            "Исходный файл и контакты на телефоне не меняются.", "muted"))
        self.contacts_next = label("", "muted")
        box.addWidget(self.contacts_next)
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(contacts)
        screen = QWidget()
        box = QVBoxLayout(screen)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Экран телефона", "stepTitle"))
        box.addWidget(label("Разблокируйте телефон. Экран откроется в отдельном окне. "
                            "Для просмотра не нужно разрешать управление.", "muted"))
        self.screen_mode = QComboBox()
        self.screen_mode.addItem("Только просмотр", "view")
        self.screen_mode.addItem("Управление мышью и клавиатурой", "control")
        self.screen_mode.setAccessibleName("Режим отображения экрана")
        box.addWidget(self.screen_mode)
        self.screen_fullscreen = QCheckBox("Открыть на весь экран")
        box.addWidget(self.screen_fullscreen)
        self.screen_consent = QCheckBox("Владелец разрешил показывать экран")
        self.screen_control_consent = QCheckBox("Владелец отдельно разрешил управление")
        box.addWidget(self.screen_consent)
        box.addWidget(self.screen_control_consent)
        self.screen_start = button("Открыть экран", self.start_screen, True)
        self.screen_stop = button("Закрыть экран", self.close_screen)
        box.addWidget(self.screen_start)
        box.addWidget(self.screen_stop)
        box.addWidget(label("Звук и автоматическая синхронизация буфера обмена отключены. "
                            "Не открывайте личные приложения и не вводите пароли за владельца. "
                            "В режиме управления действия действительно выполняются на телефоне.", "muted"))
        self.screen_home = button("К списку услуг", self.home)
        box.addWidget(self.screen_home)
        self.stack.addWidget(screen)
        apps = QWidget()
        box = QVBoxLayout(apps)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(label("Установка приложений", "stepTitle"))
        box.addWidget(label("Выберите приложения из каталога магазина. Сначала проверим файлы и совместимость, затем предложим установку.", "muted"))
        self.apps_search = QLineEdit()
        self.apps_search.setPlaceholderText("Название приложения")
        box.addWidget(self.apps_search)
        self.android_sources_button = button("RuStore и официальные источники APK", self.open_android_sources)
        box.addWidget(self.android_sources_button)
        self.apps_list = QListWidget()
        self.apps_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.apps_list.setMinimumHeight(170)
        self.apps_list.setAccessibleName("Приложения каталога")
        box.addWidget(self.apps_list)
        self.apps_all = button("Выбрать все видимые", self.apps_list.selectAll)
        self.apps_check = button("Проверить выбранные приложения", self.check_apps, True)
        self.apps_summary = label("")
        self.apps_permission = QCheckBox("Владелец разрешил установить выбранные приложения")
        self.apps_start = button("Установить проверенные приложения", self.start_apps, True)
        self.apps_results = QListWidget()
        self.apps_results.setMinimumHeight(120)
        self.apps_results.setAccessibleName("Результаты проверки и установки")
        for widget in (self.apps_all, self.apps_check, self.apps_summary,
                       self.apps_permission, self.apps_start, self.apps_results):
            box.addWidget(widget)
        box.addWidget(label("Уже установленные приложения пропускаются. Проверка версии Android не гарантирует запуск или работу приложения.", "muted"))
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(apps)
        methods = QWidget()
        box = QVBoxLayout(methods)
        box.addWidget(label("Способы установки iPhone", "stepTitle"))
        box.addWidget(label("Проверка вариантов, не разрешение установки. Владелец сам вводит данные своего аккаунта.", "muted"))
        self.ios_region = QComboBox()
        for name, key in (("Регион неизвестен","unknown"),("Россия","ru"),("ЕС","eu"),
                          ("Япония","jp"),("Бразилия","br"),("Другой регион","other")):
            self.ios_region.addItem(name,key)
        box.addWidget(self.ios_region)
        self.ios_entitled = QCheckBox("Владелец подтвердил получение приложения ранее")
        box.addWidget(self.ios_entitled)
        self.ios_purpose=QComboBox()
        for title,key in (("Обслуживание владельца","retail"),("Тест правообладателя","testing"),("Внутреннее устройство организации","internal")):
            self.ios_purpose.addItem(title,key)
        box.addWidget(self.ios_purpose)
        self.ios_publisher=QCheckBox("Разрешение издателя проверено отдельно")
        self.ios_managed=QCheckBox("Разрешённое управление и лицензия организации проверены")
        self.ios_region_eligible=QCheckBox("Условия регионального допуска Apple проверены")
        for item in (self.ios_publisher,self.ios_managed,self.ios_region_eligible):
            box.addWidget(item)
        self.ios_method_list = QComboBox()
        box.addWidget(self.ios_method_list)
        self.ios_method_detail = label("")
        box.addWidget(self.ios_method_detail)
        self.ios_method_source = label("", "muted")
        box.addWidget(self.ios_method_source)
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(methods)
        self.ios_region.currentIndexChanged.connect(self.render_ios_methods)
        self.ios_entitled.toggled.connect(self.render_ios_methods)
        self.ios_purpose.currentIndexChanged.connect(self.render_ios_methods)
        for item in (self.ios_publisher,self.ios_managed,self.ios_region_eligible):
            item.toggled.connect(self.render_ios_methods)
        self.ios_method_list.currentIndexChanged.connect(self.show_ios_method)
        catalog = QWidget()
        box = QVBoxLayout(catalog)
        box.addWidget(label("Каталог приложений iPhone", "stepTitle"))
        box.addWidget(label("История доступности приложений. Не список гарантированно устанавливаемых IPA.", "muted"))
        self.removed_search = QLineEdit()
        self.removed_search.setPlaceholderText("Название или идентификатор")
        box.addWidget(self.removed_search)
        self.removed_region = QComboBox()
        for name,key in (("Россия","ru"),("Китай","cn"),("США","us"),("Япония","jp"),("Германия","de"),("Бразилия","br")):
            self.removed_region.addItem(name,key)
        box.addWidget(self.removed_region)
        self.removed_category = QComboBox()
        for name,key in (("Все категории",None),("Финансы","finance"),("Соцсети и мессенджеры","social"),("Игры","games"),("Медиа","media"),("Утилиты","utilities"),("Госуслуги","government"),("Покупки","shopping"),("Другие","other")):
            self.removed_category.addItem(name,key)
        box.addWidget(self.removed_category)
        self.removed_status = QComboBox()
        for name,key in (("Все статусы",None),("Удаление","removed"),("Недоступность","unavailable"),("Карточка доступна","listed"),("Сервис приостановлен","service_suspended"),("Нет сведений","unknown")):
            self.removed_status.addItem(name,key)
        box.addWidget(self.removed_status)
        self.removed_count = label("")
        box.addWidget(self.removed_count)
        self.removed_list = QListWidget()
        self.removed_list.setMinimumHeight(150)
        box.addWidget(self.removed_list)
        self.removed_detail = label("")
        self.removed_source = label("", "muted")
        box.addWidget(self.removed_detail)
        box.addWidget(self.removed_source)
        box.addWidget(button("Проверить способы установки",self.open_ios_methods))
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(catalog)
        self.removed_data = ()
        self.removed_search.textChanged.connect(self.render_removed_apps)
        self.removed_region.currentIndexChanged.connect(self.render_removed_apps)
        self.removed_category.currentIndexChanged.connect(self.render_removed_apps)
        self.removed_status.currentIndexChanged.connect(self.render_removed_apps)
        self.removed_list.currentItemChanged.connect(self.show_removed_app)
        ipa = QWidget()
        box = QVBoxLayout(ipa)
        box.addWidget(label("Проверка IPA", "stepTitle"))
        box.addWidget(label("Выберите законно полученный IPA. Проверка не устанавливает и не переподписывает приложение.", "muted"))
        self.ipa_consent = QCheckBox("Владелец разрешил проверку этого файла")
        box.addWidget(self.ipa_consent)
        self.ipa_digest = QLineEdit()
        self.ipa_digest.setPlaceholderText("SHA-256 из доверенного источника (если есть)")
        box.addWidget(self.ipa_digest)
        self.ipa_bundle = QLineEdit()
        self.ipa_bundle.setPlaceholderText("Ожидаемый Bundle ID (если известен)")
        box.addWidget(self.ipa_bundle)
        self.ipa_choose = button("Выбрать IPA и проверить", self.choose_ipa, True)
        box.addWidget(self.ipa_choose)
        self.ipa_detail = label("")
        self.ipa_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.ipa_detail)
        box.addWidget(label("Локальная подпись и профиль не доказывают право установки, действительность сертификатов или работу приложения на iPhone.", "muted"))
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(ipa)
        self.ipa_consent.toggled.connect(self.controls)
        self.ipa_digest.textChanged.connect(self.invalidate_ipa)
        self.ipa_bundle.textChanged.connect(self.invalidate_ipa)
        queue = QWidget()
        box = QVBoxLayout(queue)
        box.addWidget(label("Очередь восстановления iPhone", "stepTitle"))
        box.addWidget(label("Выберите приложения. Программа проверит, какие версии уже есть на телефоне. Установка выполняется владельцем через разрешённый канал.", "muted"))
        self.ios_queue_list = QListWidget()
        self.ios_queue_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.ios_queue_list.setMinimumHeight(150)
        box.addWidget(self.ios_queue_list)
        self.ios_queue_consent = QCheckBox("Владелец разрешил проверить выбранные приложения")
        box.addWidget(self.ios_queue_consent)
        self.ios_queue_check = button("Проверить перед восстановлением", self.check_ios_queue, True)
        box.addWidget(self.ios_queue_check)
        self.ios_queue_report = label("")
        box.addWidget(self.ios_queue_report)
        self.ios_queue_verify = button("Проверить результат на телефоне", self.verify_ios_queue, True)
        box.addWidget(self.ios_queue_verify)
        self.ios_package_assess=button("Сравнить выбранные версии с этим iPhone",self.assess_ios_packages)
        box.addWidget(self.ios_package_assess)
        self.ios_package_import=button("Добавить разрешённый локальный IPA в библиотеку",self.import_ios_package)
        box.addWidget(self.ios_package_import)
        self.ios_package_report=label("")
        box.addWidget(self.ios_package_report)
        box.addWidget(button("Все официальные каналы восстановления",self.open_ios_methods))
        self.ios_install_progress=QProgressBar()
        self.ios_install_progress.hide()
        box.addWidget(self.ios_install_progress)
        self.ios_install_phase=label("")
        box.addWidget(self.ios_install_phase)
        self.ios_install_events=SimpleQueue()
        self.ios_staging_status=button("Незавершённые временные операции",self.show_ios_staging)
        box.addWidget(self.ios_staging_status)
        self.ios_transport=QComboBox()
        self.ios_transport.addItem("MSH: нативный USB / AFC","native")
        self.ios_transport.addItem("Резервный открытый CLI (только отдельный тест)","cli")
        box.addWidget(self.ios_transport)
        self.ios_test_install = button("Установить один разрешённый Ad Hoc тест",self.install_ios_test)
        box.addWidget(self.ios_test_install)
        self.ios_compat_show=button("Наблюдения совместимости выбранной версии",self.show_ios_compat)
        box.addWidget(self.ios_compat_show)
        self.ios_compat_status=QComboBox()
        for text,key in (("Точная версия присутствует","version_present"),("Запуск вручную подтверждён владельцем","launch_reported_ok"),("Владелец сообщил об ошибке запуска","launch_reported_failed")):
            self.ios_compat_status.addItem(text,key)
        box.addWidget(self.ios_compat_status)
        self.ios_compat_save=button("Сохранить наблюдение с согласия владельца",self.save_ios_compat)
        box.addWidget(self.ios_compat_save)
        self.ios_compat_report=label("")
        box.addWidget(self.ios_compat_report)
        box.addWidget(label("Не удаляйте и не заменяйте уже установленные приложения. Не передавайте пароль Apple Account сотруднику. Проверка наличия не доказывает запуск, подлинность пакета или право распространения.", "muted"))
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(queue)
        self.ios_queue_baseline = ()
        self.ios_queue_list.itemSelectionChanged.connect(self.invalidate_ios_queue)
        self.ios_queue_consent.toggled.connect(self.ios_queue_consent_changed)
        media = QWidget()
        box = QVBoxLayout(media)
        box.addWidget(label("Фото и видео iPhone","stepTitle"))
        box.addWidget(label("Показываем имена и размеры доступных файлов DCIM. Фото из iCloud, которых нет на телефоне, могут отсутствовать. Оригиналы не удаляются.","muted"))
        self.ios_media_consent = QCheckBox("Владелец разрешил просмотр имён файлов")
        box.addWidget(self.ios_media_consent)
        self.ios_media_scan = button("Найти фотографии и видео", self.scan_ios_media, True)
        box.addWidget(self.ios_media_scan)
        self.ios_media_list = QListWidget()
        self.ios_media_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.ios_media_list.setMinimumHeight(160)
        box.addWidget(self.ios_media_list)
        self.ios_media_all = button("Выбрать все", self.ios_media_list.selectAll)
        box.addWidget(self.ios_media_all)
        self.ios_media_summary = label("")
        box.addWidget(self.ios_media_summary)
        self.ios_media_start = button("Скопировать выбранное", self.copy_ios_media, True)
        box.addWidget(self.ios_media_start)
        self.ios_media_report = label("")
        box.addWidget(self.ios_media_report)
        self.ios_migration_next = button("Подключить Android и перенести копию",self.switch_ios_migration,True)
        box.addWidget(self.ios_migration_next)
        self.ios_to_ios_next = button("Подключить другой iPhone",self.switch_ios_to_ios)
        box.addWidget(self.ios_to_ios_next)
        self.ios_media_selection = ()
        self.ios_media_result = None
        box.addWidget(label("Выберите защищённую папку на ПК. Копия не шифруется программой.","muted"))
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(media)
        self.ios_media_consent.toggled.connect(self.ios_media_consent_changed)
        self.ios_media_list.itemSelectionChanged.connect(self.ios_media_selected)
        inventory_page = QWidget()
        box = QVBoxLayout(inventory_page)
        box.addWidget(label("Установленные приложения iPhone","stepTitle"))
        self.ios_inventory_consent = QCheckBox("Владелец разрешил просмотр списка приложений")
        box.addWidget(self.ios_inventory_consent)
        self.ios_inventory_load = button("Получить список", self.load_ios_inventory, True)
        box.addWidget(self.ios_inventory_load)
        self.ios_inventory_search = QLineEdit()
        self.ios_inventory_search.setPlaceholderText("Поиск по названию или Bundle ID")
        box.addWidget(self.ios_inventory_search)
        self.ios_inventory_list = QListWidget()
        self.ios_inventory_list.setMinimumHeight(180)
        box.addWidget(self.ios_inventory_list)
        self.ios_inventory_summary = label("")
        box.addWidget(self.ios_inventory_summary)
        box.addWidget(label("Список пользовательских приложений. Наличие не означает, что приложение запускается.","muted"))
        box.addWidget(button("К списку услуг", self.home))
        self.stack.addWidget(inventory_page)
        self.ios_inventory_data = ()
        self.ios_inventory_consent.toggled.connect(self.ios_inventory_consent_changed)
        self.ios_inventory_search.textChanged.connect(self.render_ios_inventory)
        backup = QWidget()
        box = QVBoxLayout(backup)
        box.addWidget(label("Резервная копия iPhone","stepTitle"))
        box.addWidget(label("Используем только зашифрованные резервные копии. Включите шифрование штатно в Finder или Apple Devices, пароль хранит только владелец.","muted"))
        self.backup_consent = QCheckBox("Владелец разрешил работу с резервной копией")
        box.addWidget(self.backup_consent)
        self.backup_check = button("Проверить шифрование", self.check_backup_encryption)
        box.addWidget(self.backup_check)
        self.backup_state = label("")
        box.addWidget(self.backup_state)
        self.backup_create = button("Создать новую резервную копию",self.create_ios_backup,True)
        box.addWidget(self.backup_create)
        self.backup_catalog = button("Найти копии этого iPhone в папке",self.find_ios_backups)
        box.addWidget(self.backup_catalog)
        self.backup_list = QListWidget()
        self.backup_list.setMinimumHeight(120)
        box.addWidget(self.backup_list)
        self.backup_verify = button("Проверить выбранную копию",self.verify_ios_backup)
        box.addWidget(self.backup_verify)
        self.backup_report = label("")
        box.addWidget(self.backup_report)
        box.addWidget(label("Копия может содержать личные данные. Выбирайте защищённый диск. Проверка хешей не гарантирует восстановление. Восстановление и удаление копий здесь недоступны.","muted"))
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(backup)
        self.backup_encrypted = False
        self.backup_consent.toggled.connect(self.backup_consent_changed)
        self.backup_list.itemSelectionChanged.connect(self.controls)
        route = QWidget()
        box=QVBoxLayout(route)
        box.addWidget(label("Перенос Android → iPhone","stepTitle"))
        box.addWidget(label("Выберите состояние iPhone. Мы не сбрасываем телефон и не меняем его настройки.","muted"))
        box.addWidget(label("Новый iPhone на экране первоначальной настройки"))
        box.addWidget(label("На Android откройте официальное приложение «Перенос на iOS». На iPhone выберите перенос с Android, соедините устройства по подсказкам Apple и дождитесь завершения. Данные выбирает владелец. Не отключайте питание."))
        box.addWidget(label("Инструкция Apple: https://support.apple.com/118670","muted"))
        box.addWidget(label("iPhone уже настроен"))
        box.addWidget(label("Сохраните нужные файлы на защищённом диске, затем подключите iPhone для проверки копии. Перенос на iPhone выполняется штатными средствами вручную."))
        self.to_iphone_export=button("Выбрать файлы Android",self.open_iphone_export,True)
        box.addWidget(self.to_iphone_export)
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(route)
        target=QWidget()
        box=QVBoxLayout(target)
        box.addWidget(label("Копия для iPhone","stepTitle"))
        self.ios_target_consent=QCheckBox("Владелец разрешил использовать промежуточную копию")
        box.addWidget(self.ios_target_consent)
        self.ios_target_check=button("Проверить исходные файлы",self.check_iphone_copy,True)
        box.addWidget(self.ios_target_check)
        self.ios_target_detail=label("")
        box.addWidget(self.ios_target_detail)
        self.ios_target_files=QListWidget()
        self.ios_target_files.setMinimumHeight(150)
        box.addWidget(self.ios_target_files)
        self.ios_target_guide=label("")
        box.addWidget(self.ios_target_guide)
        self.ios_presence_consent=QCheckBox("Владелец разрешил проверку выбранных фото и видео на новом iPhone")
        box.addWidget(self.ios_presence_consent)
        self.ios_presence_scan=button("Найти файлы на новом iPhone",self.scan_ios_presence)
        box.addWidget(self.ios_presence_scan)
        self.ios_presence_list=QListWidget()
        self.ios_presence_list.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.ios_presence_list.setMinimumHeight(120)
        box.addWidget(self.ios_presence_list)
        self.ios_presence_check=button("Сравнить выбранные файлы с оригиналами",self.check_ios_presence,True)
        box.addWidget(self.ios_presence_check)
        self.ios_presence_report=label("")
        box.addWidget(self.ios_presence_report)
        self.ios_target_verified=False
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(target)
        self.ios_target_package=None
        self.ios_target_consent.toggled.connect(self.ios_target_consent_changed)
        self.ios_presence_consent.toggled.connect(self.ios_presence_consent_changed)
        self.ios_presence_list.itemSelectionChanged.connect(self.controls)
        ios_route=QWidget()
        box=QVBoxLayout(ios_route)
        box.addWidget(label("Перенос iPhone → iPhone","stepTitle"))
        box.addWidget(label("Новый iPhone — Быстрое начало (Quick Start)"))
        box.addWidget(label("На старом iPhone включите Wi-Fi и Bluetooth, разблокируйте его. Включите новый iPhone рядом и следуйте подсказкам Apple. Выберите прямой перенос или восстановление из iCloud. Держите устройства рядом и подключёнными к питанию до завершения."))
        box.addWidget(label("https://support.apple.com/102659","muted"))
        box.addWidget(label("Уже настроенный iPhone — выборочный перенос"))
        box.addWidget(label("Сохраните выбранные фото и видео на защищённом ПК, проверьте копию и отправьте файлы через AirDrop. Существующие данные не сбрасываются."))
        self.ios_to_ios_export=button("Выбрать фото и видео",self.open_ios_to_ios_export,True)
        box.addWidget(self.ios_to_ios_export)
        box.addWidget(label("Резервная копия — отдельный сценарий"))
        box.addWidget(label("Для полного восстановления используйте штатные средства Apple. Оно может потребовать стирания настроенного устройства. Hub не выполняет сброс, восстановление или перенос удалённых приложений автоматически. Quick Start не гарантирует восстановление недоступных приложений."))
        box.addWidget(label("https://support.apple.com/119967","muted"))
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(ios_route)
        contact_target=QWidget()
        box=QVBoxLayout(contact_target)
        box.addWidget(label("Перенос контактов — целевой телефон","stepTitle"))
        self.contact_target_consent=QCheckBox("Владелец разрешил использовать VCF")
        box.addWidget(self.contact_target_consent)
        self.contact_target_check=button("Проверить исходный VCF",self.check_contact_target,True)
        box.addWidget(self.contact_target_check)
        self.contact_target_detail=label("")
        box.addWidget(self.contact_target_detail)
        self.contact_compare=button("Сравнить с VCF, экспортированным с целевого телефона",self.compare_contact_target)
        box.addWidget(self.contact_compare)
        self.contact_compare_result=label("")
        box.addWidget(self.contact_compare_result)
        box.addWidget(label("Импорт выполняется владельцем штатным приложением контактов. Совпадение номера не доказывает личность или успешность нового импорта.","muted"))
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(contact_target)
        self.contact_target_package=None
        self.contact_target_verified=False
        self.contact_target_consent.toggled.connect(self.contact_target_changed)
        self.contact_destination.currentIndexChanged.connect(self.invalidate_contact_package)
        formats=QWidget()
        box=QVBoxLayout(formats)
        box.addWidget(label("Совместимость файлов","stepTitle"))
        box.addWidget(label("Оценка по расширению предварительная. Конвертация создаёт отдельную копию; возможны потери качества, HDR, прозрачности, метаданных и дополнительных дорожек.","muted"))
        self.format_consent=QCheckBox("Владелец разрешил обработку выбранных файлов")
        box.addWidget(self.format_consent)
        self.format_target=QComboBox()
        self.format_target.addItem("Android","android")
        self.format_target.addItem("iPhone","ios")
        box.addWidget(self.format_target)
        self.format_pick=button("Проверить форматы файлов",self.pick_formats)
        self.format_convert=button("Создать JPEG или MP4 из одного файла",self.convert_format,True)
        box.addWidget(self.format_pick)
        box.addWidget(self.format_convert)
        self.format_list=QListWidget()
        box.addWidget(self.format_list)
        self.format_result=label("")
        box.addWidget(self.format_result)
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(formats)
        self.format_consent.toggled.connect(self.format_changed)
        self.format_target.currentIndexChanged.connect(self.invalidate_formats)
        universal=QWidget()
        box=QVBoxLayout(universal)
        box.addWidget(label("Мастер переноса данных","stepTitle"))
        self.universal_source=label("")
        box.addWidget(self.universal_source)
        self.universal_target=QComboBox()
        self.universal_target.addItem("Новый Android","android")
        self.universal_target.addItem("Новый iPhone","ios")
        box.addWidget(self.universal_target)
        self.universal_kind=QComboBox()
        self.universal_kind.addItem("Фото, видео и доступные файлы","media")
        self.universal_kind.addItem("Контакты (VCF)","contacts")
        box.addWidget(self.universal_kind)
        self.universal_detail=label("")
        box.addWidget(self.universal_detail)
        box.addWidget(button("Продолжить",self.continue_universal,True))
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(universal)
        repository=QWidget()
        box=QVBoxLayout(repository)
        box.addWidget(label("Центральный каталог версий","stepTitle"))
        box.addWidget(label("Только разрешённые вашей организации версии. Метка максимальной сборки Android не гарантирует совместимость. Загрузка не устанавливает приложение и не меняет локальные разрешения.","muted"))
        self.distribution_list=QListWidget()
        box.addWidget(self.distribution_list)
        self.distribution_list.itemSelectionChanged.connect(self.controls)
        self.distribution_refresh=button("Обновить каталог",self.open_distribution)
        box.addWidget(self.distribution_refresh)
        self.distribution_download=button("Скачать и проверить выбранный пакет",self.download_distribution)
        box.addWidget(self.distribution_download)
        self.distribution_observation=QComboBox()
        for name,status in (("Точная версия присутствует","version_present"),("Запуск проверен владельцем","launch_reported_ok"),("Владелец сообщил об ошибке запуска","launch_reported_failed")):
            self.distribution_observation.addItem(name,status)
        box.addWidget(self.distribution_observation)
        self.distribution_report=button("Отправить наблюдение совместимости iOS",self.report_distribution)
        box.addWidget(self.distribution_report)
        self.distribution_detail=label("")
        box.addWidget(self.distribution_detail)
        box.addWidget(button("К списку услуг",self.home))
        self.stack.addWidget(repository)
        self.universal_target.currentIndexChanged.connect(self.render_universal)
        self.universal_kind.currentIndexChanged.connect(self.render_universal)
        self.batch_progress = QProgressBar()
        self.batch_progress.setTextVisible(False)
        self.batch_progress_label = label("", "muted")
        self.batch_cancel = button("Остановить после текущего файла", self.cancel_batch)
        for widget in (self.batch_progress, self.batch_progress_label, self.batch_cancel):
            self.layout.addWidget(widget)

        self.consent.toggled.connect(self.on_consent)
        self.import_consent.toggled.connect(self.on_import_consent)
        self.contacts_consent.toggled.connect(self.on_contacts_consent)
        self.contacts_search.textChanged.connect(self.render_contacts)
        self.contacts_filter.currentIndexChanged.connect(self.render_contacts)
        self.screen_mode.currentIndexChanged.connect(self.screen_mode_changed)
        self.screen_consent.toggled.connect(self.controls)
        self.screen_control_consent.toggled.connect(self.controls)
        self.apps_search.textChanged.connect(self.render_apps)
        self.apps_list.itemSelectionChanged.connect(self.invalidate_apps)
        self.apps_permission.toggled.connect(self.controls)
        self.folders.currentIndexChanged.connect(self.controls)
        self.reset()

    def reset(self):
        self.brand = None
        self.busy = False
        self.path = None
        self.request_path = None
        self.destination = None
        self.billing_account=None
        self.billing_details.clear()
        self.billing_history.clear()
        self.billing_history.hide()
        self.distribution_list.clear()
        self.distribution_detail.clear()
        self.billing_notice.setText("Коммерческий режим: обновите тарифы." if self.billing_enabled else "Автономный режим: коммерческий учёт отключён.")
        self.clear_batch()
        self.clear_import()
        self.clear_contacts()
        self.clear_screen()
        self.clear_apps()
        self.clear_ios_methods()
        self.clear_removed_apps()
        self.clear_ipa()
        self.clear_ios_queue()
        self.clear_ios_media()
        self.clear_ios_inventory()
        self.clear_ios_backup()
        self.clear_ios_target()
        self.clear_contact_target()
        self.clear_formats()
        self.consent.setChecked(False)
        self.folders.clear()
        self.folders.addItem("Сначала подтвердите разрешение")
        self.list.clear()
        self.location.clear()
        self.notice.clear()
        self.device.clear()
        for widget in (self.diag_model, self.diag_battery, self.diag_memory, self.diag_packages):
            widget.clear()
        self.diag_bar.setValue(0)
        self.diag_bar.hide()
        self.diag_hint.setText("Заряд батареи — не показатель её износа. Память показана для доступного раздела.")
        self.stack.setCurrentIndex(0)
        self.controls()

    def open_session(self, brand, model):
        self.reset()
        self.brand = brand
        self.device.setText("Подключено: " + (model or brand))
        if brand == APPLE:
            self.unavailable.setText("Доступны диагностика, VCF, экспорт DCIM, список приложений, проверка IPA, сопровождение восстановления и пилот резервного копирования. Автоматическая установка ещё в разработке.")
        else:
            self.unavailable.setText("Полный перенос на новый телефон — в разработке.")
        self.controls()

    def controls(self, *_):
        billing_visible=self.billing_enabled and self.brand is not None
        self.distribution_open.setVisible(billing_visible)
        enabled=billing_visible and not self.busy and not self.screen_running
        self.distribution_open.setEnabled(enabled)
        self.distribution_refresh.setEnabled(enabled)
        selected=self.distribution_list.selectedItems()
        self.distribution_download.setEnabled(enabled and len(selected)==1)
        self.distribution_report.setEnabled(enabled and self.brand==APPLE and len(selected)==1 and selected[0].data(Qt.ItemDataRole.UserRole)["platform"]=="ios")
        for widget in (self.billing_refresh,self.billing_reconcile,self.billing_details,self.billing_toggle):
            widget.setVisible(billing_visible)
        self.billing_refresh.setEnabled(billing_visible and not self.busy and not self.screen_running)
        self.billing_reconcile.setEnabled(billing_visible and not self.busy and not self.screen_running)
        self.billing_toggle.setEnabled(billing_visible and not self.busy)
        if not billing_visible:
            self.billing_history.hide()
        active = self.brand is not None and self.brand != APPLE and not self.busy
        self.diagnostics.setEnabled(self.brand is not None and not self.busy)
        self.files.setEnabled(active)
        self.migrate.setEnabled(active and self.switch_phone is not None)
        self.to_iphone.setEnabled(active and self.switch_phone is not None)
        self.to_iphone_export.setEnabled(active)
        self.import_files.setEnabled(active)
        self.contacts.setEnabled(self.brand is not None and not self.busy)
        self.universal_migration.setEnabled(self.brand is not None and not self.busy and self.switch_phone is not None)
        self.format_button.setEnabled(self.brand is not None and not self.busy)
        format_allowed=self.brand is not None and not self.busy and self.format_consent.isChecked()
        self.format_pick.setEnabled(format_allowed)
        self.format_convert.setEnabled(format_allowed)
        contact_target_allowed=self.brand is not None and not self.busy and self.contact_target_package is not None and self.contact_target_consent.isChecked()
        self.contact_target_check.setEnabled(contact_target_allowed)
        self.contact_compare.setEnabled(contact_target_allowed and self.contact_target_verified)
        self.screen.setEnabled(active and self.stop_screen is not None)
        self.apps.setEnabled(active)
        self.ios_methods.setEnabled(self.brand == APPLE and not self.busy)
        self.removed_apps.setEnabled(self.brand == APPLE and not self.busy)
        self.ipa_button.setEnabled(self.brand == APPLE and not self.busy and sys.platform!="win32")
        self.ios_queue.setEnabled(self.brand == APPLE and not self.busy)
        ios_active = self.brand == APPLE and not self.busy
        self.ios_media.setEnabled(ios_active and sys.platform!="win32")
        self.ios_migrate.setEnabled(ios_active and self.switch_phone is not None and sys.platform!="win32")
        self.ios_to_ios.setEnabled(ios_active and self.switch_phone is not None)
        self.ios_to_ios_export.setEnabled(ios_active and sys.platform!="win32")
        self.ios_inventory.setEnabled(ios_active)
        self.ios_backup.setEnabled(ios_active)
        self.ios_target_check.setEnabled(ios_active and self.ios_target_package is not None and self.ios_target_consent.isChecked())
        presence_route=self.ios_target_package is not None and self.ios_target_package.source_platform=="ios"
        presence_allowed=ios_active and presence_route and self.ios_target_verified and self.ios_target_consent.isChecked() and sys.platform!="win32"
        for widget in (self.ios_presence_consent,self.ios_presence_scan,self.ios_presence_list,self.ios_presence_check,self.ios_presence_report):
            widget.setVisible(presence_route)
        self.ios_presence_consent.setEnabled(presence_allowed)
        self.ios_presence_scan.setEnabled(presence_allowed and self.ios_presence_consent.isChecked())
        self.ios_presence_check.setEnabled(presence_allowed and self.ios_presence_consent.isChecked() and bool(self.ios_presence_list.selectedItems()))
        backup_allowed=ios_active and self.backup_consent.isChecked()
        self.backup_check.setEnabled(backup_allowed)
        self.backup_create.setEnabled(backup_allowed and self.backup_encrypted)
        self.backup_catalog.setEnabled(backup_allowed)
        item=self.backup_list.currentItem()
        self.backup_verify.setEnabled(backup_allowed and item is not None and item.data(Qt.ItemDataRole.UserRole).status in ("baseline_present","baseline_created","integrity_ok","integrity_mismatch"))
        media_allowed=ios_active and self.ios_media_consent.isChecked() and sys.platform!="win32"
        self.ios_media_scan.setEnabled(media_allowed)
        self.ios_media_all.setEnabled(media_allowed and any(self.ios_media_list.item(i).data(Qt.ItemDataRole.UserRole) is not None for i in range(self.ios_media_list.count())))
        self.ios_media_start.setEnabled(media_allowed and bool(self.ios_media_list.selectedItems()))
        report=self.ios_media_result
        self.ios_migration_next.setEnabled(media_allowed and self.switch_phone is not None
            and bool(self.ios_media_selection) and report is not None and not report.disconnected
            and report.copied==len(self.ios_media_selection) and all(o.sha256 for o in report.outcomes))
        self.ios_to_ios_next.setEnabled(self.ios_migration_next.isEnabled())
        self.ios_inventory_load.setEnabled(ios_active and self.ios_inventory_consent.isChecked())
        queue_allowed = self.brand == APPLE and not self.busy and self.ios_queue_consent.isChecked()
        self.ios_queue_check.setEnabled(queue_allowed and bool(self.ios_queue_list.selectedItems()))
        self.ios_queue_verify.setEnabled(queue_allowed and bool(self.ios_queue_baseline))
        self.ios_test_install.setEnabled(queue_allowed and sys.platform=="darwin"
            and not self.billing_enabled and bool(os.getenv("MSH_IOS_TEST_POLICY"))
            and len(self.ios_queue_baseline)==1 and self.ios_queue_baseline[0].status=="absent"
            and self.ios_queue_baseline[0].package.method=="adhoc_test")
        self.ios_transport.setEnabled(self.ios_test_install.isEnabled())
        self.ios_staging_status.setEnabled(queue_allowed)
        selected=queue_allowed and len(self.ios_queue_list.selectedItems())==1
        self.ios_package_assess.setEnabled(queue_allowed and sys.platform=="darwin" and 0<len(self.ios_queue_list.selectedItems())<=20)
        self.ios_package_import.setEnabled(bool(selected and sys.platform=="darwin" and
            self.ios_queue_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole).sha256))
        self.ios_compat_show.setEnabled(bool(selected))
        self.ios_compat_save.setEnabled(bool(selected))
        self.ipa_choose.setEnabled(self.brand == APPLE and not self.busy and self.ipa_consent.isChecked() and sys.platform!="win32")
        self.stack.setEnabled(not self.busy)
        allowed = active and self.consent.isChecked()
        self.folders.setEnabled(allowed)
        self.open_folder.setEnabled(allowed and self.folders.currentData() is not None)
        self.list.setEnabled(allowed)
        item = self.list.currentItem()
        self.select.setEnabled(allowed and item is not None and len(self.list.selectedItems()) <= 1)
        self.up.setEnabled(allowed and self.path is not None and PurePosixPath(self.path).parent != BASE)
        self.mark_all.setEnabled(allowed and self.list.count() > 0)
        self.batch_selected.setEnabled(allowed and bool(self.list.selectedItems()))
        self.batch_folder.setEnabled(allowed and bool(self.path or self.folders.currentData()))
        self.batch_all_roots.setEnabled(allowed and any(self.folders.itemData(i) for i in range(self.folders.count())))
        self.batch_start.setEnabled(allowed and self.plan is not None and bool(self.plan.entries)
                                    and self.report is None)
        self.batch_retry.setEnabled(allowed and self.report is not None
                                    and not self.report.disconnected and bool(self.report.remaining.entries))
        self.migration_next.setEnabled(allowed and self.switch_phone is not None and self.plan is not None
                                        and self.report is not None and bool(self.plan.entries)
                                        and not self.report.disconnected
                                        and self.report.copied == len(self.plan.entries)
                                        and all(o.sha256 for o in self.report.outcomes))
        self.migration_ios_next.setEnabled(self.migration_next.isEnabled())
        incoming = active and self.import_consent.isChecked()
        self.import_consent.setEnabled(active and self.import_report is None)
        self.import_choose.setEnabled(incoming and self.migration_package is None)
        self.import_folder.setEnabled(incoming and self.migration_package is None)
        self.import_target.setEnabled(incoming and self.migration_package is None)
        self.import_start.setEnabled(incoming and self.import_plan is not None
                                     and bool(self.import_plan.entries) and self.import_report is None)
        contact_allowed = self.brand is not None and not self.busy and self.contacts_consent.isChecked()
        self.contacts_choose.setEnabled(contact_allowed)
        for widget in (self.contacts_search, self.contacts_filter, self.contacts_list, self.contacts_save):
            widget.setEnabled(contact_allowed and self.contacts_book is not None)
        self.contacts_clean.setEnabled(contact_allowed and bool(self.contact_exact))
        self.contact_prepare.setEnabled(contact_allowed and self.contacts_book is not None and self.switch_phone is not None)
        self.contact_switch.setEnabled(contact_allowed and self.contact_package is not None and self.switch_phone is not None)
        idle_screen = active and not self.screen_running
        control_mode = self.screen_mode.currentData() == "control"
        self.screen_mode.setEnabled(idle_screen)
        self.screen_fullscreen.setEnabled(idle_screen)
        self.screen_consent.setEnabled(idle_screen)
        self.screen_control_consent.setVisible(control_mode)
        self.screen_control_consent.setEnabled(idle_screen and control_mode)
        self.screen_start.setEnabled(idle_screen and self.screen_consent.isChecked()
                                     and (not control_mode or self.screen_control_consent.isChecked()))
        self.screen_stop.setEnabled(self.screen_running)
        self.screen_home.setEnabled(not self.screen_running and not self.busy)
        self.apps_all.setEnabled(active and self.apps_list.count()>0)
        self.android_sources_button.setEnabled(active)
        self.apps_check.setEnabled(active and bool(self.apps_list.selectedItems()))
        self.apps_permission.setEnabled(active and bool(self.apps_ready))
        self.apps_start.setEnabled(active and bool(self.apps_ready) and self.apps_permission.isChecked())

    def set_busy(self, busy):
        self.busy = busy
        self.controls()

    def request(self, action, args=()):
        if self.busy:
            return False
        self.notice.setText("Копируем и проверяем файлы. Не отключайте телефон."
                            if action in ("export", "batch_copy", "import_copy", "migration_copy","ios_media_copy") else "Выполняем проверку…")
        if not self.submit(action, args):
            self.notice.setText("Подключение не подтверждено. Попробуйте снова.")
        else:
            self.set_busy(True)
            return True
        return False

    def refresh_billing(self):
        if self.billing_refresh.isEnabled():
            self.billing_account=None
            self.request("billing_overview")

    def open_distribution(self):
        if not self.distribution_open.isEnabled():return
        self.stack.setCurrentIndex(21)
        self.distribution_list.clear()
        self.distribution_detail.clear()
        self.request("distribution_catalog")

    def download_distribution(self):
        if not self.distribution_download.isEnabled():return
        row=self.distribution_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
        directory=QFileDialog.getExistingDirectory(self,"Защищённая папка для пакета")
        if not directory:return
        reply=QMessageBox.question(self,"Загрузка пакета",
            "Подтвердите получение разрешённого пакета в защищённое хранилище. Не устанавливает приложение, не производит списание.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if reply==QMessageBox.StandardButton.Yes and self.distribution_download.isEnabled() and self.distribution_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)==row:
            self.request("distribution_download",(row,directory,True))

    def report_distribution(self):
        if not self.distribution_report.isEnabled():return
        row=self.distribution_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
        status=self.distribution_observation.currentData()
        reply=QMessageBox.question(self,"Передача наблюдения",
            "Подтвердите согласие владельца на передачу модели, версии iOS, версии приложения и указанного результата центральному серверу. Если выбран запуск, он должен быть проверен владельцем вручную. Серийный номер не передаётся.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if reply==QMessageBox.StandardButton.Yes and self.distribution_report.isEnabled() and self.distribution_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)==row and self.distribution_observation.currentData()==status:
            self.request("distribution_observe",(row,status,True))

    def reconcile_billing(self):
        if self.billing_reconcile.isEnabled():
            self.request("billing_reconcile")

    def toggle_billing_history(self):
        self.billing_history.setVisible(self.billing_history.isHidden())

    def render_billing(self,result):
        account=result["account"]
        self.billing_account=account
        names={"internal":"Внутренняя сеть","wallet":"Разовые услуги","credits":"Пакет","unlimited":"Безлимит"}
        reserved=account["reserved"]
        tariffs=" · ".join(f'{s["name"]}: {s["price"]/100:.2f} ₽ / {s["units"]} ед.'
            for s in account["services"] if s["id"] in ("app.install","data.migrate","backup.create"))
        self.billing_details.setText(
            f'{account["name"]} / {account["store"]} / {account["employee"]}\n'
            f'{names.get(account["plan"],account["plan"])} · Доступно: {account["wallet"]/100:.2f} ₽ / {account["credits"]} ед.\n'
            f'В резерве: {reserved.get("wallet",0)/100:.2f} ₽ / {reserved.get("credits",0)} ед.\n'+tariffs
            +(f'\nПодписка до: {account["expires"]}' if account["expires"] else ""))
        self.billing_history.clear()
        statuses={"reserved":"Резерв","succeeded":"Подтверждено администратором","failed":"Неуспешно, без списания","cancelled":"Отменено"}
        for op in result["history"]:
            suffix=" / ожидает сверки" if op["review_pending"] else ""
            self.billing_history.addItem(f'{op["created"][:19]} · {op["service"]} · {statuses.get(op["status"],op["status"])}{suffix} · {op["id"]}')
        self.billing_notice.setText("Есть локальный незавершённый запрос. Выполните сверку." if result["pending"] else "Тарифы обновлены. Списание после независимой проверки.")

    def home(self):
        if self.busy or self.screen_running:
            return
        self.consent.setChecked(False)
        self.clear_batch()
        self.clear_import()
        self.clear_contacts()
        self.clear_screen()
        self.clear_apps()
        self.clear_ios_methods()
        self.clear_removed_apps()
        self.clear_ipa()
        self.clear_ios_queue()
        self.clear_ios_media()
        self.clear_ios_inventory()
        self.clear_ios_backup()
        self.clear_ios_target()
        self.clear_contact_target()
        self.clear_formats()
        self.list.clear()
        self.folders.clear()
        self.folders.addItem("Сначала подтвердите разрешение")
        self.path = None
        self.location.clear()
        self.notice.clear()
        self.stack.setCurrentIndex(0)
        self.controls()

    def open_diagnostics(self):
        for widget in (self.diag_model, self.diag_battery, self.diag_memory, self.diag_packages):
            widget.clear()
        self.diag_bar.hide()
        self.stack.setCurrentIndex(1)
        self.request("diagnostics")

    def clear_ios_methods(self):
        self.ios_region.setCurrentIndex(0)
        self.ios_entitled.setChecked(False)
        self.ios_purpose.setCurrentIndex(0)
        for item in (self.ios_publisher,self.ios_managed,self.ios_region_eligible):
            item.setChecked(False)
        self.ios_method_list.clear()
        self.ios_method_detail.clear()
        self.ios_method_source.clear()
        self.ios_decisions = ()

    def clear_removed_apps(self):
        self.removed_data = ()
        self.removed_search.clear()
        self.removed_region.setCurrentIndex(0)
        self.removed_category.setCurrentIndex(0)
        self.removed_status.setCurrentIndex(0)
        self.removed_list.clear()
        self.removed_count.clear()
        self.removed_detail.clear()
        self.removed_source.clear()

    def clear_ipa(self):
        self.ipa_consent.setChecked(False)
        self.ipa_digest.clear()
        self.ipa_bundle.clear()
        self.ipa_detail.clear()

    def clear_ios_queue(self):
        self.ios_queue_baseline = ()
        self.ios_install_events=SimpleQueue()
        self.ios_install_progress.hide()
        self.ios_install_phase.clear()
        self.ios_package_report.clear()
        self.ios_transport.setCurrentIndex(0)
        self.ios_queue_consent.setChecked(False)
        self.ios_queue_list.clear()
        self.ios_queue_report.clear()
        self.ios_compat_report.clear()

    def clear_ios_media(self):
        self.ios_media_selection=()
        self.ios_media_result=None
        self.ios_media_consent.setChecked(False)
        self.ios_media_list.clear()
        self.ios_media_summary.clear()
        self.ios_media_report.clear()

    def ios_media_consent_changed(self, checked):
        if not checked:
            self.ios_media_selection=()
            self.ios_media_result=None
            self.ios_media_list.clear()
            self.ios_media_summary.clear()
            self.ios_media_report.clear()
        self.controls()

    def ios_media_selected(self):
        items=[i.data(Qt.ItemDataRole.UserRole) for i in self.ios_media_list.selectedItems()]
        self.ios_media_summary.setText(f"Выбрано: {len(items)} · {size_text(sum(e.size for e in items))}")
        self.controls()

    def open_ios_media(self):
        if self.brand!=APPLE or self.busy:
            return
        self.clear_ios_media()
        self.stack.setCurrentIndex(12)
        self.notice.setText("Получите разрешение владельца.")

    def open_ios_migration(self):
        if self.brand!=APPLE or self.busy:
            return
        self.open_ios_media()
        self.notice.setText("Шаг 1 из 2. Выберите фото и видео старого iPhone. Сначала сохраним проверенную копию на ПК, затем подключим Android.")

    def switch_ios_migration(self):
        if self.switch_phone and self.ios_migration_next.isEnabled() and not self.busy:
            self.switch_phone(self.ios_media_selection,self.ios_media_result)

    def open_ios_to_ios(self):
        if self.brand==APPLE and not self.busy:
            self.stack.setCurrentIndex(17)
            self.notice.setText("Выберите сценарий по состоянию нового iPhone.")

    def open_ios_to_ios_export(self):
        if self.brand==APPLE and not self.busy:
            self.open_ios_media()
            self.notice.setText("Шаг 1 из 2. Сохраните выбранные файлы старого iPhone, затем нажмите «Подключить другой iPhone».")

    def switch_ios_to_ios(self):
        if self.switch_phone and self.ios_to_ios_next.isEnabled() and not self.busy:
            self.switch_phone(self.ios_media_selection,self.ios_media_result,"ios")

    def scan_ios_media(self):
        if self.ios_media_scan.isEnabled():
            self.ios_media_selection=()
            self.ios_media_result=None
            self.ios_media_list.clear()
            self.ios_media_report.clear()
            self.request("ios_media_scan",(True,))

    def copy_ios_media(self):
        if not self.ios_media_start.isEnabled():
            return
        entries=tuple(i.data(Qt.ItemDataRole.UserRole) for i in self.ios_media_list.selectedItems())
        dest=QFileDialog.getExistingDirectory(self,"Выберите защищённую папку")
        if not dest or not self.ios_media_start.isEnabled():
            return
        answer=QMessageBox.question(self,"Подтвердите копирование",
            f"Скопировать {len(entries)} файлов ({size_text(sum(e.size for e in entries))})? Владелец согласен?",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if answer!=QMessageBox.StandardButton.Yes or not self.ios_media_start.isEnabled() or entries!=tuple(i.data(Qt.ItemDataRole.UserRole) for i in self.ios_media_list.selectedItems()):
            return
        self.job=Job()
        self.ios_media_selection=entries
        self.ios_media_result=None
        if self.request("ios_media_copy",(entries,dest,self.job,True)):
            self.batch_progress.setRange(0,len(entries))
            self.batch_progress.setValue(0)
            self.batch_progress_label.setText("Проверяем свободное место…")
            self.batch_progress.show()
            self.batch_progress_label.show()
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job=None

    def clear_ios_inventory(self):
        self.ios_inventory_data=()
        self.ios_inventory_consent.setChecked(False)
        self.ios_inventory_search.clear()
        self.ios_inventory_list.clear()
        self.ios_inventory_summary.clear()

    def clear_ios_backup(self):
        self.backup_encrypted=False
        self.backup_consent.setChecked(False)
        self.backup_state.clear()
        self.backup_list.clear()
        self.backup_report.clear()

    def backup_consent_changed(self, checked):
        if not checked:
            self.backup_encrypted=False
            self.backup_state.clear()
            self.backup_list.clear()
            self.backup_report.clear()
        self.controls()

    def open_ios_backup(self):
        if self.brand!=APPLE or self.busy:
            return
        self.clear_ios_backup()
        self.stack.setCurrentIndex(14)
        self.notice.setText("Сначала получите разрешение владельца.")

    def check_backup_encryption(self):
        if self.backup_check.isEnabled():
            self.backup_encrypted=False
            self.backup_state.clear()
            self.request("ios_backup_status",(True,))

    def start_backup_job(self,action,path):
        self.job=Job()
        if self.request(action,(path,self.job,True)):
            self.batch_progress.setRange(0,0)
            self.batch_progress.show()
            self.batch_progress_label.setText("Выполняется операция. Точный прогресс неизвестен.")
            self.batch_progress_label.show()
            self.batch_cancel.setText("Остановить операцию")
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job=None

    def create_ios_backup(self):
        if not self.backup_create.isEnabled():
            return
        directory=QFileDialog.getExistingDirectory(self,"Выберите защищённый диск или папку")
        if not directory or not self.backup_create.isEnabled():
            return
        reply=QMessageBox.question(self,"Подтвердите резервное копирование",
            "Создать зашифрованную резервную копию в новой папке? Владелец согласен и хранит пароль, выбран защищённый диск?",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if reply==QMessageBox.StandardButton.Yes and self.backup_create.isEnabled():
            self.start_backup_job("ios_backup_create",directory)

    def find_ios_backups(self):
        if not self.backup_catalog.isEnabled():
            return
        directory=QFileDialog.getExistingDirectory(self,"Выберите папку резервных копий")
        if directory and self.backup_catalog.isEnabled():
            self.backup_list.clear()
            self.request("ios_backup_catalog",(directory,True))

    def verify_ios_backup(self):
        if self.backup_verify.isEnabled():
            item=self.backup_list.currentItem().data(Qt.ItemDataRole.UserRole)
            self.start_backup_job("ios_backup_verify",item.root)

    def render_backup(self,report):
        labels={"baseline_created":"Копия завершена, создана контрольная ведомость",
                "baseline_present":"Есть контрольная ведомость, требуется проверка",
                "no_baseline":"Нет контрольной ведомости",
                "integrity_ok":"Локальные контрольные суммы совпадают",
                "integrity_mismatch":"Обнаружено изменение файлов",
                "cancelled":"Операция остановлена","timeout":"Превышено время ожидания",
                "incomplete":"Завершённость не подтверждена"}
        state=labels.get(report.status,report.status)
        self.backup_report.setText(f"{state}\n{report.model} {report.version}\nФайлов: {report.files} · {size_text(report.size)}\nВремя: {report.seconds} с\nПапка: {report.root or 'не создана'}")
        return state

    def ios_inventory_consent_changed(self, checked):
        if not checked:
            self.ios_inventory_data=()
            self.ios_inventory_list.clear()
            self.ios_inventory_summary.clear()
            self.ios_inventory_search.clear()
        self.controls()

    def open_ios_inventory(self):
        if self.brand!=APPLE or self.busy:
            return
        self.clear_ios_inventory()
        self.stack.setCurrentIndex(13)
        self.notice.setText("Получите разрешение на просмотр списка приложений.")

    def load_ios_inventory(self):
        if self.ios_inventory_load.isEnabled():
            self.ios_inventory_data=()
            self.render_ios_inventory()
            self.request("ios_inventory",(True,))

    def render_ios_inventory(self,*_):
        q=self.ios_inventory_search.text().strip().casefold()
        self.ios_inventory_list.clear()
        for bundle,name,version,build in self.ios_inventory_data:
            if q not in (bundle+" "+(name or "")).casefold():
                continue
            self.ios_inventory_list.addItem(f"{name or bundle}\n{bundle} · {version or 'версия неизвестна'} ({build or 'сборка неизвестна'})")
        self.ios_inventory_summary.setText(f"Показано: {self.ios_inventory_list.count()} из {len(self.ios_inventory_data)}")

    def invalidate_ios_queue(self, *_):
        self.ios_queue_baseline = ()
        self.ios_queue_report.clear()
        self.ios_compat_report.clear()
        self.ios_package_report.clear()
        self.ios_queue_consent.setChecked(False)
        self.controls()

    def ios_queue_consent_changed(self, checked):
        if not checked:
            self.ios_queue_baseline = ()
            self.ios_queue_report.clear()
            self.ios_compat_report.clear()
        self.controls()

    def open_ios_queue(self):
        if self.brand != APPLE or self.busy:
            return
        self.clear_ios_queue()
        self.stack.setCurrentIndex(11)
        self.request("ios_queue_catalog")

    def check_ios_queue(self):
        if not self.ios_queue_check.isEnabled():
            return
        selected = tuple(i.data(Qt.ItemDataRole.UserRole) for i in self.ios_queue_list.selectedItems())
        self.ios_queue_baseline = ()
        self.ios_queue_report.clear()
        self.request("ios_queue_check", (selected, True))

    def verify_ios_queue(self):
        if self.ios_queue_verify.isEnabled():
            self.request("ios_queue_verify", (self.ios_queue_baseline, True))

    def install_ios_test(self):
        if not self.ios_test_install.isEnabled():
            return
        baseline=self.ios_queue_baseline
        backend=self.ios_transport.currentData()
        reply=QMessageBox.question(self,"Разрешённый Ad Hoc тест",
            "Транспорт: "+self.ios_transport.currentText()+". Подтверждаете разрешение правообладателя и согласие владельца на тест зарегистрированного устройства? Не используется для коммерческого восстановления чужих приложений. Автоматического повтора нет.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if reply==QMessageBox.StandardButton.Yes and self.ios_queue_baseline is baseline and self.ios_test_install.isEnabled() and self.ios_transport.currentData()==backend:
            self.ios_queue_baseline=()
            events=self.ios_install_events=SimpleQueue()
            def progress(phase,done=0,total=0):
                events.put((phase,done,total))
            if self.request("ios_test_install",(baseline[0].package,True,True,backend,progress)):
                self.ios_install_progress.setRange(0,0)
                self.ios_install_progress.show()
                self.ios_install_phase.setText("Предварительная проверка…")
            self.controls()

    def assess_ios_packages(self):
        if self.ios_package_assess.isEnabled():
            self.ios_package_report.clear()
            selected=tuple(i.data(Qt.ItemDataRole.UserRole) for i in self.ios_queue_list.selectedItems())
            self.request("ios_package_assess",(selected,True))

    def show_ios_staging(self):
        if self.ios_staging_status.isEnabled():
            self.request("ios_staging_status")

    def import_ios_package(self):
        if not self.ios_package_import.isEnabled():return
        p=self.ios_queue_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
        source,_=QFileDialog.getOpenFileName(self,"Утверждённый IPA","", "IPA (*.ipa)")
        if not source:return
        reply=QMessageBox.question(self,"Локальная библиотека",
            "Подтверждаете разрешение владельца/правообладателя хранить данный IPA? Будут проверены контрольная сумма и метаданные. Импорт не создаёт право установки.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if reply==QMessageBox.StandardButton.Yes and self.ios_package_import.isEnabled() and self.ios_queue_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)==p:
            self.request("ios_package_import",(p,source,True))

    def show_ios_compat(self):
        if self.ios_compat_show.isEnabled():
            p=self.ios_queue_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
            self.request("ios_compat_list",(p,))

    def save_ios_compat(self):
        if not self.ios_compat_save.isEnabled():return
        p=self.ios_queue_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)
        status=self.ios_compat_status.currentData()
        reply=QMessageBox.question(self,"Наблюдение совместимости",
            "Владелец согласен сохранить модель, iOS, версию приложения и выбранный результат? Для результата запуска требуется фактическая ручная проверка владельцем. Это не доказательство установки выбранным способом.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if reply==QMessageBox.StandardButton.Yes and self.ios_compat_save.isEnabled() and self.ios_queue_list.selectedItems()[0].data(Qt.ItemDataRole.UserRole)==p and self.ios_compat_status.currentData()==status:
            self.request("ios_compat_record",(p,status,True))

    def render_ios_queue(self, results, final=False):
        states = {"absent":"Не найдено","present_exact":"Нужная версия уже есть",
                  "present_other":"Другая версия уже есть","preexisting":"Было до восстановления",
                  "new_version_observed":"Нужная версия появилась после проверки"}
        guides = {"purchase":"Владелец проверяет историю покупок App Store.",
                  "library":"Проверить архив IPA в Hub; восстановление App Store выполняется официальным способом.",
                  "adhoc_test":"Только тест правообладателя на зарегистрированном устройстве. Требуется отдельная доверенная конфигурация.",
                  "configurator":"Apple Configurator: владелец входит в свой аккаунт, выбирает только этот телефон, Add Apps. Не выполняйте Prepare, Erase или установку профилей."}
        lines = []
        for r in results:
            line = r.package.name+" — "+states.get(r.status,r.status)
            if not final and r.status == "absent":
                line += "\n"+guides[r.package.method]+"\n"+ios_route(r.package,platform=sys.platform,test_policy=os.getenv("MSH_IOS_TEST_POLICY"),commercial=self.billing_enabled).reason
            if r.version:
                line += " ("+r.version+" / "+r.build+")"
            lines.append(line)
        self.ios_queue_report.setText("\n\n".join(lines))

    def invalidate_ipa(self, *_):
        self.ipa_detail.clear()

    def open_ipa(self):
        if self.brand != APPLE or self.busy:
            return
        self.clear_ipa()
        self.stack.setCurrentIndex(10)
        self.notice.setText("Выберите файл после разрешения владельца.")

    def choose_ipa(self):
        if not self.ipa_choose.isEnabled():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Выберите IPA", "", "IPA (*.ipa *.IPA)")
        if not path or not self.ipa_choose.isEnabled():
            return
        digest = self.ipa_digest.text().strip() or None
        bundle = self.ipa_bundle.text().strip() or None
        self.ipa_detail.clear()
        self.request("ipa_inspect", (path,digest,bundle,True))

    def open_removed_apps(self):
        if self.brand != APPLE or self.busy:
            return
        from .ios_catalog import load
        self.clear_removed_apps()
        self.stack.setCurrentIndex(9)
        try:
            self.removed_data = load()
        except (ValueError, OSError, KeyError, TypeError):
            self.notice.setText("Каталог не удалось прочитать. Обратитесь к администратору.")
            return
        self.render_removed_apps()
        self.notice.setText("Выберите приложение и регион. Все установки пока требуют проверки.")

    def render_removed_apps(self, *_):
        from .ios_catalog import search
        apps = search(self.removed_data,self.removed_search.text(),self.removed_region.currentData(),
                      self.removed_category.currentData(),self.removed_status.currentData())
        self.removed_list.clear()
        for app in apps:
            item=QListWidgetItem(app.name)
            item.setData(Qt.ItemDataRole.UserRole,app)
            self.removed_list.addItem(item)
        self.removed_count.setText(f"Найдено: {len(apps)} из {len(self.removed_data)}")
        self.show_removed_app()

    def show_removed_app(self, *_):
        from .ios_catalog import describe
        item=self.removed_list.currentItem()
        if item is None:
            self.removed_detail.clear()
            self.removed_source.clear()
            return
        app=item.data(Qt.ItemDataRole.UserRole)
        region=self.removed_region.currentData()
        self.removed_detail.setText(describe(app,region))
        obs=app.latest(region)
        self.removed_source.setText("\n".join(o.day+" — "+o.source for o in
            sorted((o for o in app.observations if o.region==region),key=lambda o:o.day,reverse=True)))

    def open_ios_methods(self):
        if self.brand != APPLE or self.busy:
            return
        self.clear_ios_methods()
        self.stack.setCurrentIndex(8)
        self.render_ios_methods()
        self.notice.setText("Сравните официальные каналы. Только утверждённые Ad Hoc тесты имеют собственный исполнитель.")

    def render_ios_methods(self, *_):
        from .ios_methods import Context, evaluate
        self.ios_decisions = evaluate(Context(region=self.ios_region.currentData() or "unknown",
            owner_entitled=self.ios_entitled.isChecked(),purpose=self.ios_purpose.currentData() or "retail",
            publisher_authorized=self.ios_publisher.isChecked(),managed_authorized=self.ios_managed.isChecked(),
            region_eligible=self.ios_region_eligible.isChecked()))
        self.ios_method_list.clear()
        labels = {"guide":"Инструкция", "review":"Нужна проверка", "blocked":"Не подходит"}
        for item in self.ios_decisions:
            self.ios_method_list.addItem(labels[item.status]+" — "+item.method.title)
        self.show_ios_method()

    def show_ios_method(self, *_):
        from .ios_methods import REVIEWED
        i = self.ios_method_list.currentIndex()
        if i < 0 or i >= len(getattr(self, "ios_decisions", ())):
            return
        item = self.ios_decisions[i]
        m = item.method
        self.ios_method_detail.setText(item.reason+"\n\nЧто нужно: "+m.account+"\nДля кого: "+m.scope+"\n\n"+m.guide)
        self.ios_method_source.setText("Источник ("+REVIEWED+"): "+m.url)

    def clear_apps(self):
        self.apps_catalog = ()
        self.apps_ready = ()
        self.apps_permission.setChecked(False)
        self.apps_search.clear()
        self.apps_list.clear()
        self.apps_results.clear()
        self.apps_summary.clear()

    def invalidate_apps(self, *_):
        self.apps_ready = ()
        self.apps_permission.setChecked(False)
        self.apps_results.clear()
        self.apps_summary.clear()
        self.controls()

    def render_apps(self, *_):
        self.apps_list.clear()
        query = self.apps_search.text().strip().casefold()
        for app in self.apps_catalog:
            if query in (app.name+" "+app.package).casefold():
                item = QListWidgetItem(app.name+" · "+app.package+" · "+str(app.version))
                item.setData(Qt.ItemDataRole.UserRole, app)
                self.apps_list.addItem(item)
        self.invalidate_apps()

    def open_apps(self):
        self.clear_apps()
        self.stack.setCurrentIndex(7)
        self.request("apps_catalog")

    def open_android_sources(self):
        if self.busy or self.brand==APPLE:return
        from .android_source_dialog import AndroidSourcesDialog
        AndroidSourcesDialog(self).exec()

    def check_apps(self):
        selected = tuple(item.data(Qt.ItemDataRole.UserRole) for item in self.apps_list.selectedItems())
        if not selected or self.busy:
            return
        self.invalidate_apps()
        self.request("apps_check", (selected,))

    def start_apps(self):
        apps = self.apps_ready
        if not self.apps_start.isEnabled():
            return
        answer = QMessageBox.question(self,"Подтвердите установку",
            f"Установить {len(apps)} приложений на подключённый телефон? Уже установленные приложения будут пропущены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes or apps is not self.apps_ready or not self.apps_start.isEnabled():
            return
        self.job = Job()
        if self.request("apps_install", (apps,self.job,True)):
            self.batch_progress.setRange(0,len(apps))
            self.batch_progress.setValue(0)
            self.batch_progress_label.setText("Установка приложений…")
            self.batch_progress.show()
            self.batch_progress_label.show()
            self.batch_cancel.setText("Остановить после текущего приложения")
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job = None

    def render_app_checks(self, checks):
        names = {"ready":"Готово к установке","existing":"Уже установлено","missing":"Файл отсутствует",
                 "hash":"Контрольная сумма не совпала","metadata":"Неверные данные APK","invalid":"Подпись или файл не прошли проверку",
                 "incompatible":"Версия Android ниже требуемой","installed":"Установка подтверждена",
                 "uncertain":"Результат не подтверждён — проверьте телефон","pending":"Не установлено"}
        self.apps_results.clear()
        for check in checks:
            self.apps_results.addItem(check.app.name+" — "+names.get(check.status,"Проверьте результат"))

    def clear_screen(self):
        self.screen_running = False
        self.screen_consent.setChecked(False)
        self.screen_control_consent.setChecked(False)
        self.screen_mode.setCurrentIndex(0)
        self.screen_fullscreen.setChecked(False)

    def screen_mode_changed(self, *_):
        self.screen_control_consent.setChecked(False)
        self.screen_consent.setChecked(False)
        self.controls()

    def open_screen(self):
        if not self.brand or self.brand == APPLE or self.busy:
            return
        self.clear_screen()
        self.stack.setCurrentIndex(6)
        self.notice.setText("Выберите режим и получите разрешение владельца.")
        self.controls()

    def start_screen(self):
        if not self.screen_start.isEnabled():
            return
        mode = self.screen_mode.currentData()
        self.request("screen_start", (mode, self.screen_fullscreen.isChecked(),
                                     self.screen_consent.isChecked(),
                                     self.screen_control_consent.isChecked()))

    def close_screen(self):
        if self.stop_screen:
            self.stop_screen()

    def screen_finished(self, message):
        self.clear_screen()
        self.notice.setText(message)
        self.controls()

    def clear_contacts(self):
        self.contact_package=None
        self.contacts_book = None
        self.contact_exact = set()
        self.contact_possible = set()
        self.contacts_consent.setChecked(False)
        self.contacts_search.clear()
        self.contacts_filter.setCurrentIndex(0)
        self.contacts_list.clear()
        self.contacts_summary.clear()
        self.contacts_next.clear()

    def on_contacts_consent(self, checked):
        if not checked:
            self.clear_contacts()
        self.controls()

    def open_contacts(self):
        self.clear_contacts()
        self.contacts_guide.setText(
            "На iPhone откройте «Контакты» → «Списки». Удерживайте нужный список, выберите «Экспорт» и сохраните VCF. "
            "Передайте файл на компьютер согласованным с владельцем способом."
            if self.brand == APPLE else
            "На телефоне откройте «Контакты». Найдите раздел управления контактами и экспорт в VCF. "
            "Сохраните файл, затем скопируйте его на компьютер. Названия пунктов зависят от модели.")
        self.stack.setCurrentIndex(5)
        self.controls()
        self.contacts_consent.setFocus()

    def choose_contacts(self):
        if self.busy or not self.contacts_consent.isChecked():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Выберите телефонную книгу", "", "Контакты (*.vcf *.VCF)")
        if not path or not self.brand or not self.contacts_consent.isChecked() or self.busy:
            return
        self.contacts_book = None
        self.contact_package=None
        self.contact_exact = set()
        self.contact_possible = set()
        self.contacts_summary.clear()
        self.contacts_list.clear()
        self.contacts_next.clear()
        self.request("contacts_load", (path, True))

    def render_contacts(self, *_):
        self.contacts_list.clear()
        if not self.contacts_book:
            return
        query = self.contacts_search.text().strip().casefold()
        key = phone_key(query)
        mode = self.contacts_filter.currentIndex()
        for i, card in enumerate(self.contacts_book.cards):
            if mode == 1 and i not in self.contact_possible:
                continue
            if mode == 2 and i not in self.contact_exact:
                continue
            fields = (card.name, *card.phones, *card.emails)
            if query and not any(query in value.casefold() for value in fields) and not (
                key and any(key == phone_key(p) for p in card.phones)):
                continue
            marker = " [точная копия]" if i in self.contact_exact else " [совпадает номер]" if i in self.contact_possible else ""
            self.contacts_list.addItem(card.name + marker + "\n" + " · ".join((*card.phones, *card.emails)))

    def save_contacts_file(self):
        self.confirm_contact_save(False)

    def invalidate_contact_package(self,*_):
        self.contact_package=None
        self.controls()

    def prepare_contact_transfer(self):
        if not self.contact_prepare.isEnabled():
            return
        book=self.contacts_book
        target=self.contact_destination.currentData()
        clean=False
        if self.contact_exact:
            reply=QMessageBox.question(self,"Точные копии","Исключить полностью одинаковые карточки из новой копии? Различающиеся записи сохраняются.",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
            clean=reply==QMessageBox.StandardButton.Yes
        path,_=QFileDialog.getSaveFileName(self,"Сохраните VCF на защищённом диске","contacts-transfer.vcf","Контакты (*.vcf)")
        if path and self.contacts_book is book and self.contact_prepare.isEnabled() and target==self.contact_destination.currentData():
            self.contact_package=None
            self.request("contacts_prepare",(book,path,target,clean,True))

    def switch_contact_transfer(self):
        if self.contact_switch.isEnabled():
            self.switch_phone(self.contact_package,None,self.contact_package.target_platform)

    def clear_contact_target(self):
        self.contact_target_package=None
        self.contact_target_verified=False
        self.contact_target_consent.setChecked(False)
        self.contact_target_detail.clear()
        self.contact_compare_result.clear()

    def contact_target_changed(self,*_):
        self.contact_target_verified=False
        self.contact_target_detail.clear()
        self.contact_compare_result.clear()
        self.controls()

    def open_contact_target(self,package):
        self.clear_contact_target()
        self.contact_target_package=package
        self.stack.setCurrentIndex(18)
        self.notice.setText("Получите разрешение владельца нового телефона.")
        self.controls()

    def check_contact_target(self):
        if self.contact_target_check.isEnabled():
            self.contact_target_verified=False
            self.contact_target_detail.clear()
            self.request("contacts_handoff_check",(self.contact_target_package,True))

    def compare_contact_target(self):
        if not self.contact_compare.isEnabled():
            return
        p=self.contact_target_package
        path,_=QFileDialog.getOpenFileName(self,"Выберите VCF, экспортированный с нового телефона","","Контакты (*.vcf *.VCF)")
        if path and self.contact_compare.isEnabled() and self.contact_target_package is p:
            self.request("contacts_compare",(p,path,True))

    def clear_formats(self):
        self.format_consent.setChecked(False)
        self.format_list.clear()
        self.format_result.clear()

    def invalidate_formats(self,*_):
        self.format_list.clear()
        self.format_result.clear()

    def format_changed(self,*_):
        if not self.format_consent.isChecked():
            self.invalidate_formats()
        self.controls()

    def open_formats(self):
        self.clear_formats()
        self.stack.setCurrentIndex(19)
        self.controls()

    def pick_formats(self):
        if not self.format_pick.isEnabled():
            return
        paths,_=QFileDialog.getOpenFileNames(self,"Выберите локальные файлы")
        if paths and self.format_pick.isEnabled():
            self.request("format_check",(tuple(paths),self.format_target.currentData(),True))

    def convert_format(self):
        if not self.format_convert.isEnabled():
            return
        from .formats import IMAGES,VIDEOS
        source,_=QFileDialog.getOpenFileName(self,"Выберите локальный файл")
        if not source or not self.format_convert.isEnabled():
            return
        suffix=Path(source).suffix.lower()
        ext=".jpg" if suffix in IMAGES else ".mp4" if suffix in VIDEOS else None
        if ext is None:
            self.notice.setText("Формат не поддерживается для конвертации.")
            return
        destination,_=QFileDialog.getSaveFileName(self,"Новая копия на защищённом диске",Path(source).stem+"-converted"+ext)
        if destination and self.format_convert.isEnabled():
            self.request("format_convert",(source,destination,True))

    def open_universal_migration(self):
        if not self.universal_migration.isEnabled():
            return
        self.universal_source.setText("Исходный телефон: "+self.brand)
        self.universal_target.setCurrentIndex(0)
        self.universal_kind.setCurrentIndex(0)
        self.stack.setCurrentIndex(20)
        self.render_universal()

    def render_universal(self,*_):
        if self.universal_kind.currentData()=="contacts":
            msg="VCF: экспорт владельцем, проверенная копия, новое подключение и ручной импорт."
        elif self.universal_target.currentData()=="android":
            msg="Пакетный перенос доступных файлов через ПК с проверкой контрольных сумм."
        else:
            msg="Официальный перенос при настройке или проверенная копия с ручным импортом."
        self.universal_detail.setText(msg)

    def continue_universal(self):
        if not self.universal_migration.isEnabled():
            return
        target=self.universal_target.currentData()
        if self.universal_kind.currentData()=="contacts":
            self.open_contacts()
            self.contact_destination.setCurrentIndex(self.contact_destination.findData(target))
        elif self.brand==APPLE:
            self.open_ios_to_ios() if target=="ios" else self.open_ios_migration()
        else:
            self.open_to_iphone() if target=="ios" else self.open_migration()

    def save_clean_contacts(self):
        self.confirm_contact_save(True)

    def confirm_contact_save(self, clean):
        book = self.contacts_book
        if self.busy or not self.contacts_consent.isChecked() or not book:
            return
        if clean:
            reply = QMessageBox.question(self, "Подтвердите очистку копии",
                f"Исключить {len(self.contact_exact)} полностью одинаковых карточек из новой копии? "
                "Карточки с различиями останутся. Исходник не изменится.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                return
        if self.contacts_book is not book or not self.contacts_consent.isChecked():
            return
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить новую копию контактов", "contacts-copy.vcf", "Контакты (*.vcf)")
        if path and self.contacts_book is book and self.contacts_consent.isChecked() and not self.busy:
            self.request("contacts_save", (book, path, clean, True))

    def open_files(self):
        self.stack.setCurrentIndex(2)
        self.controls()
        self.consent.setFocus()

    def open_migration(self):
        self.open_files()
        self.notice.setText("Шаг 1 из 2. Выберите данные старого телефона и сохраните их в защищённую папку на ПК. После проверки копии подключим новый Android.")

    def open_to_iphone(self):
        if self.brand and self.brand!=APPLE and not self.busy:
            self.stack.setCurrentIndex(15)
            self.notice.setText("Выберите подходящий вариант по состоянию iPhone.")

    def open_iphone_export(self):
        self.open_files()
        self.notice.setText("Сохраните выбранные файлы на защищённом диске. После полного копирования нажмите «Подключить настроенный iPhone».")

    def switch_to_iphone(self):
        if self.switch_phone and self.migration_ios_next.isEnabled() and not self.busy:
            self.switch_phone(self.plan,self.report,"ios")

    def clear_ios_target(self):
        self.ios_target_package=None
        self.clear_ios_presence()
        self.ios_target_consent.setChecked(False)
        self.ios_target_detail.clear()
        self.ios_target_files.clear()
        self.ios_target_guide.clear()

    def ios_target_consent_changed(self,checked):
        self.clear_ios_presence()
        self.ios_target_files.clear()
        self.ios_target_guide.clear()
        self.ios_target_detail.clear()
        if checked and self.ios_target_package:
            self.ios_target_detail.setText(f"Файлов: {len(self.ios_target_package.plan.entries)} · {size_text(self.ios_target_package.plan.bytes)}")
        self.controls()

    def open_ios_migration_target(self,package):
        self.clear_ios_target()
        self.ios_target_package=package
        self.stack.setCurrentIndex(16)
        self.notice.setText("iPhone подключён. Получите отдельное разрешение владельца на работу с копией.")
        self.controls()

    def check_iphone_copy(self):
        if not self.ios_target_check.isEnabled():
            return
        self.clear_ios_presence()
        self.ios_target_guide.clear()
        self.ios_target_files.clear()
        self.job=Job()
        if self.request("ios_migration_check",(self.ios_target_package,self.job,True)):
            self.batch_progress.setRange(0,len(self.ios_target_package.plan.entries))
            self.batch_progress.setValue(0)
            self.batch_progress.show()
            self.batch_progress_label.show()
            self.batch_progress_label.setText("Проверяем исходные файлы…")
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job=None

    def clear_ios_presence(self):
        self.ios_target_verified=False
        self.ios_presence_consent.setChecked(False)
        self.ios_presence_list.clear()
        self.ios_presence_report.clear()

    def ios_presence_consent_changed(self,checked):
        if not checked:
            self.ios_presence_list.clear()
            self.ios_presence_report.clear()
        self.controls()

    def scan_ios_presence(self):
        if self.ios_presence_scan.isEnabled():
            self.ios_presence_list.clear()
            self.ios_presence_report.clear()
            self.request("ios_target_scan",(self.ios_target_package,True))

    def check_ios_presence(self):
        if not self.ios_presence_check.isEnabled():
            return
        entries=tuple(i.data(Qt.ItemDataRole.UserRole) for i in self.ios_presence_list.selectedItems())
        self.ios_presence_report.clear()
        self.job=Job()
        if self.request("ios_target_presence",(self.ios_target_package,entries,self.job,True)):
            self.batch_progress.setRange(0,len(entries))
            self.batch_progress.setValue(0)
            self.batch_progress.show()
            self.batch_progress_label.show()
            self.batch_progress_label.setText("Сравниваем выбранные файлы…")
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job=None

    def plan_all_roots(self):
        selections = tuple((self.folders.itemData(i), "directory") for i in range(self.folders.count())
                           if self.folders.itemData(i))
        self.prepare_batch(selections)

    def switch_for_migration(self):
        if self.switch_phone and self.migration_next.isEnabled() and not self.busy:
            self.switch_phone(self.plan, self.report)

    def clear_import(self):
        self.migration_package = None
        self.import_plan = None
        self.import_report = None
        self.import_list.clear()
        self.import_summary.clear()
        self.import_location.clear()
        self.import_consent.setChecked(False)

    def on_import_consent(self, checked):
        if not checked:
            self.import_plan = None
            self.import_report = None
            self.import_list.clear()
            self.import_summary.clear()
            self.import_location.clear()
        elif self.migration_package is not None:
            self.show_result("import_plan", self.migration_package.plan)
        self.controls()

    def open_import(self):
        self.clear_batch()
        self.clear_import()
        self.stack.setCurrentIndex(4)
        self.controls()
        self.import_consent.setFocus()

    def open_migration_target(self, package):
        self.open_import()
        self.migration_package = package
        self.import_target.setCurrentIndex(self.import_target.findData("Download"))
        self.notice.setText("Шаг 2 из 2. Новый Android подключён. Разрешите использование копии и подтвердите перенос. Файлы появятся в новой папке «Загрузки».")
        if package.source_platform=="ios":
            self.notice.setText("Шаг 2 из 2. Перенос с iPhone. Разрешите использование копии. Оригинальные форматы сохранятся в «Загрузках»; появление в галерее не гарантировано.")
        self.controls()

    def choose_import_files(self):
        if not self.import_consent.isChecked() or self.busy:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "Выберите файлы для переноса")
        self.prepare_import_selection(paths)

    def choose_import_folder(self):
        if not self.import_consent.isChecked() or self.busy:
            return
        path = QFileDialog.getExistingDirectory(self, "Выберите папку для переноса")
        if path:
            self.prepare_import_selection([path])

    def prepare_import_selection(self, paths):
        if not paths or not self.brand or self.busy or not self.import_consent.isChecked() or self.migration_package:
            return
        self.clear_batch()
        self.import_plan = None
        self.import_report = None
        self.import_list.clear()
        self.import_summary.clear()
        self.import_location.clear()
        self.request("import_plan", (tuple(paths), True))

    def start_import(self):
        plan = self.import_plan
        if not plan or not plan.entries or self.import_report or self.busy or not self.import_consent.isChecked():
            return
        target = self.import_target.currentData()
        reply = QMessageBox.question(self, "Подтвердите перенос",
            f"Добавить {len(plan.entries)} файлов ({size_text(plan.bytes)}) в новую папку "
            f"«{FOLDERS[target]}» на подключённом телефоне? Владелец согласен?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if (reply != QMessageBox.StandardButton.Yes or self.import_plan is not plan
                or not self.brand or not self.import_consent.isChecked() or self.busy):
            return
        self.job = Job()
        action = "migration_copy" if self.migration_package is not None else "import_copy"
        args = (self.migration_package, self.job, True) if self.migration_package is not None else (plan, target, self.job, True)
        if self.request(action, args):
            self.batch_progress.setRange(0, len(plan.entries))
            self.batch_progress.setValue(0)
            self.batch_progress_label.setText("Проверка свободного места…")
            self.batch_progress.show()
            self.batch_progress_label.show()
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job = None

    def on_consent(self, checked):
        if checked:
            self.request("roots")
        else:
            self.clear_batch()
            self.list.clear()
            self.folders.clear()
            self.folders.addItem("Сначала подтвердите разрешение")
            self.path = None
            self.location.clear()
        self.controls()

    def root_clicked(self):
        if self.consent.isChecked() and self.folders.currentData():
            self.open_path(self.folders.currentData())

    def open_path(self, path):
        if not self.consent.isChecked():
            return
        self.request_path = path
        self.request("files", (path, True))

    def go_up(self):
        if self.path and PurePosixPath(self.path).parent != BASE:
            self.open_path(str(PurePosixPath(self.path).parent))

    def select_item(self):
        if (not self.consent.isChecked() or self.busy or not self.list.currentItem()
                or len(self.list.selectedItems()) > 1):
            return
        data = self.list.currentItem().data(Qt.ItemDataRole.UserRole)
        if data["kind"] == "directory":
            self.open_path(data["path"])
            return
        destination, _ = QFileDialog.getSaveFileName(self, "Куда сохранить файл?", data["name"])
        if not destination:
            return
        confirm = QMessageBox.question(self, "Подтвердите копирование",
            "Владелец согласен скопировать этот файл в выбранную папку? Оригинал не будет удалён.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if confirm != QMessageBox.StandardButton.Yes:
            return
        if not self.brand or not self.consent.isChecked() or self.busy:
            return
        self.destination = destination
        self.request("export", (data["path"], destination, True))

    def clear_batch(self):
        self.plan = None
        self.report = None
        self.job = None
        self.batch_summary.clear()
        self.batch_destination.clear()
        self.batch_results.clear()
        self.batch_progress.hide()
        self.batch_progress_label.hide()
        self.batch_cancel.hide()

    def plan_selected(self):
        selected = [item.data(Qt.ItemDataRole.UserRole) for item in self.list.selectedItems()]
        self.prepare_batch(tuple((item["path"], item["kind"]) for item in selected))

    def plan_folder(self):
        path = self.path or self.folders.currentData()
        if path:
            self.prepare_batch(((path, "directory"),))

    def prepare_batch(self, selections):
        if not self.consent.isChecked() or self.busy or not selections:
            return
        self.clear_batch()
        self.request("batch_plan", (selections, True))

    def start_batch(self):
        if not self.plan or not self.plan.entries or self.busy or not self.consent.isChecked():
            return
        plan = self.plan
        destination = QFileDialog.getExistingDirectory(self, "Куда сохранить копию?")
        if destination and self.plan is plan:
            self.confirm_batch(plan, destination, None)

    def retry_batch(self):
        if not self.report or self.report.disconnected or self.busy or not self.consent.isChecked():
            return
        plan = self.report.remaining
        if plan.entries:
            self.confirm_batch(plan, str(Path(self.report.root).parent), self.report.root)

    def confirm_batch(self, plan, destination, retry_root):
        snapshot = self.plan
        reply = QMessageBox.question(self, "Подтвердите копирование",
            f"Скопировать {len(plan.entries)} файлов ({size_text(plan.bytes)})? "
            "Оригиналы останутся на телефоне. Владелец согласен?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if (reply != QMessageBox.StandardButton.Yes or not self.brand or self.plan is not snapshot
                or self.busy or not self.consent.isChecked()):
            return
        self.job = Job()
        if self.request("batch_copy", (plan, destination, self.job, True, retry_root)):
            self.batch_progress.setRange(0, len(plan.entries))
            self.batch_progress.setValue(0)
            self.batch_progress_label.setText("Подготовка копирования…")
            self.batch_progress.show()
            self.batch_progress_label.show()
            self.batch_cancel.setEnabled(True)
            self.batch_cancel.show()
        else:
            self.job = None

    def cancel_batch(self):
        if self.job:
            self.job.cancel.set()
            self.batch_cancel.setEnabled(False)
            self.batch_progress_label.setText("Останавливаем операцию…" if self.stack.currentIndex()==14 else "Остановка после текущего файла…")

    def poll_batch(self):
        while True:
            try:phase,done,total=self.ios_install_events.get_nowait()
            except Empty:break
            titles={"preflight":"Проверка пакета и разрешений","upload":"Передача IPA","readback":"Обратная проверка SHA-256","install":"Установка на iPhone (точный прогресс неизвестен)","inventory":"Проверка версии и сборки","cleanup":"Очистка собственного временного файла","finished":"Завершено","uncertain":"Требуется сверка"}
            self.ios_install_phase.setText(titles.get(phase,"Проверка")+" · "+f"{done}/{total} байт" if total else titles.get(phase,"Проверка"))
            self.ios_install_progress.setRange(0,100 if total else 0)
            if total:self.ios_install_progress.setValue(done*100//total)
        if not self.job:
            return
        while True:
            try:
                processed, total, copied, done_bytes, total_bytes = self.job.progress.get_nowait()
            except Empty:
                break
            self.batch_progress.setRange(0, total)
            self.batch_progress.setValue(processed)
            if self.stack.currentIndex() == 7:
                self.batch_progress_label.setText(f"Обработано {processed} из {total} · Установлено {copied}")
            elif self.stack.currentIndex()==16:
                self.batch_progress_label.setText(f"Обработано {processed} из {total} · Совпали контрольные суммы: {copied}")
            else:
                self.batch_progress_label.setText(
                    f"Проверено {processed} из {total} · Скопировано {copied} · "
                    f"{size_text(done_bytes)} из {size_text(total_bytes)}")

    def stop_progress(self):
        self.poll_batch()
        self.job = None
        self.batch_cancel.hide()
        self.batch_cancel.setText("Остановить после текущего файла")

    def show_error(self, message):
        self.stop_progress()
        self.ios_install_progress.hide()
        if self.stack.currentIndex()==14:
            self.batch_progress.hide()
            self.batch_progress_label.hide()
        self.set_busy(False)
        self.notice.setText(message)

    def show_result(self, action, result):
        self.set_busy(False)
        if action=="distribution_catalog":
            self.distribution_list.clear()
            from .distribution_client import newest_android_ids
            latest=newest_android_ids(result)
            for r in result:
                suffix=" · Макс. доступная сборка" if r["id"] in latest else ""
                item=QListWidgetItem(f'{r["name"]} · {r["platform"]} · {r["version"]} ({r["build"]})'+suffix)
                item.setData(Qt.ItemDataRole.UserRole,r)
                self.distribution_list.addItem(item)
            self.distribution_detail.setText(f"Доступных версий: {len(result)}")
        elif action=="distribution_download":
            self.distribution_detail.setText("SHA-256 проверен. Пакет сохранён: "+str(result)+". Установка и локальное разрешение не изменены.")
        elif action=="distribution_observe":
            self.distribution_detail.setText("Наблюдение передано. Не является подтверждением установки или списания.")
        elif action == "billing_overview":
            self.render_billing(result)
            self.notice.setText("Учёт обновлён. Можно продолжить услугу.")
        elif action == "billing_reconcile":
            self.billing_notice.setText(result)
            self.billing_account=None
            self.notice.setText("Обновите тарифы и историю.")
        elif action == "diagnostics":
            battery, storage = result["battery"], result["storage"]
            device = result["device"]
            ios = device.get("platform") == "ios"
            self.diag_model.setText(f"{device.get('manufacturer','')} {device.get('model','')} · {'iOS / iPadOS' if ios else 'Android'} {device.get('os','')}"
                                    + (f" · сборка {device['build']}" if device.get("build") else ""))
            charge = battery["charge_percent"]
            temperature = battery["temperature_c"]
            self.diag_battery.setText("Заряд: " + ("нет данных" if charge is None else f"{charge:g}%")
                                     + ("  ·  Температура: " + f"{temperature:g} °C" if temperature is not None else ""))
            if ios:
                charging = battery.get("charging")
                external = battery.get("external_power")
                self.diag_battery.setText(self.diag_battery.text() +
                    (" · Заряжается" if charging is True else " · Не заряжается" if charging is False else " · Статус зарядки недоступен") +
                    (" · Питание подключено" if external is True else ""))
            total, used = storage["total_bytes"], storage["used_bytes"]
            available = storage["available_bytes"]
            self.diag_memory.setText("Доступно: " + (gb(available) if available is not None else "нет данных")
                                     + (" из " + gb(total) if total is not None else ""))
            self.diag_bar.setVisible(total is not None and used is not None and total > 0)
            self.diag_bar.setValue(min(100, max(0, round(100 * used / total))) if total and used is not None else 0)
            self.diag_packages.setText("Максимальная ёмкость и циклы: не считываются этим модулем."
                                       if ios else "Установленных пакетов (включая системные): " + str(result["package_count"]))
            self.diag_hint.setText("Для оценки износа откройте на телефоне «Настройки → Аккумулятор → Состояние аккумулятора» (название зависит от модели). Память — доступный раздел данных, не паспортная ёмкость."
                                   if ios else "Заряд батареи — не показатель её износа. Память показана для доступного раздела.")
            self.notice.setText("Проверка завершена")
        elif action == "roots":
            self.folders.clear()
            for name, title in FOLDERS.items():
                if result.get(name):
                    self.folders.addItem(title, str(BASE / name))
            if not self.folders.count():
                self.folders.addItem("Нет доступных папок")
            self.notice.setText("Выберите папку")
        elif action == "files":
            self.path = self.request_path
            self.location.setText("Папка: " + str(PurePosixPath(self.path).relative_to(BASE)))
            self.list.clear()
            for data in result:
                text = ("Папка: " if data["kind"] == "directory" else "Файл: ") + data["name"]
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, data)
                self.list.addItem(item)
            self.notice.setText("Выберите файл или папку" if result else "Папка пуста")
        elif action == "export":
            self.notice.setText("Готово. Копия проверена. Оригинал остался на телефоне.")
        elif action == "batch_plan":
            self.plan = result
            self.batch_summary.setText(f"Выбрано: {len(result.entries)} файлов · {size_text(result.bytes)}")
            self.batch_results.clear()
            for entry in result.entries:
                self.batch_results.addItem(str(PurePosixPath(entry.source).relative_to(BASE))
                                           + " · " + size_text(entry.size))
            self.notice.setText("Выберите защищённую папку на компьютере." if result.entries else "В выбранных папках нет файлов.")
            self.stack.setCurrentIndex(3)
        elif action == "batch_copy":
            self.stop_progress()
            if self.report and self.report.root == result.root:
                outcomes = {o.entry.source: o for o in self.report.outcomes}
                outcomes.update({o.entry.source: o for o in result.outcomes})
                result = Report(result.root, tuple(outcomes.values()), result.disconnected)
            self.report = result
            self.batch_results.clear()
            for outcome in result.outcomes:
                name = str(PurePosixPath(outcome.entry.source).relative_to(BASE))
                state = {"copied": "Готово", "failed": "Ошибка", "pending": "Не скопировано"}[outcome.status]
                reason = {"space": "мало места", "changed": "файл изменился",
                          "exists": "копия уже существует", "integrity": "проверка не пройдена",
                          "io": "ошибка доступа или копирования", "connection": "нет подключения",
                          "cancelled": "остановлено"}.get(outcome.reason, "")
                self.batch_results.addItem(f"{state}: {name}" + (f" — {reason}" if reason else ""))
            self.batch_destination.setText("Копия: " + result.root)
            failed = sum(o.status == "failed" for o in result.outcomes)
            pending = len(result.outcomes) - result.copied - failed
            self.batch_summary.setText(f"Сохранено: {result.copied} · Ошибки: {failed} · Осталось: {pending}")
            self.notice.setText("Копирование завершено." if not failed and not pending
                                else "Пакет завершён не полностью. Проверьте результаты.")
        elif action == "import_plan":
            self.import_plan = result
            self.import_summary.setText(f"Выбрано: {len(result.entries)} файлов · {size_text(result.bytes)}")
            self.import_list.clear()
            for entry in result.entries:
                self.import_list.addItem(entry.relative + " · " + size_text(entry.size))
            self.notice.setText("Выберите папку назначения на телефоне." if result.entries else "В выбранной папке нет файлов.")
        elif action in ("import_copy", "migration_copy"):
            self.stop_progress()
            self.import_report = result
            self.import_list.clear()
            for outcome in result.outcomes:
                state = {"copied": "Готово", "failed": "Ошибка", "pending": "Не перенесено"}[outcome.status]
                reason = {"space": "мало места", "changed": "исходник изменился", "integrity": "проверка не пройдена",
                          "io": "ошибка доступа", "inspect": "проверьте папку на телефоне",
                          "connection": "нет подключения", "cancelled": "остановлено"}.get(outcome.reason, "")
                self.import_list.addItem(f"{state}: {outcome.entry.relative}" + (f" — {reason}" if reason else ""))
            failed = sum(o.status == "failed" for o in result.outcomes)
            pending = len(result.outcomes) - result.copied - failed
            self.import_summary.setText(f"Перенесено: {result.copied} · Ошибки: {failed} · Осталось: {pending}")
            self.import_location.setText("Папка на телефоне: " + str(PurePosixPath(result.root).relative_to(BASE))
                                         if result.root else "Папка не создана.")
            self.notice.setText("Перенос проверен. Найдите файлы в приложении «Файлы» на телефоне."
                                if not failed and not pending else
                                "Перенос завершён не полностью. Проверьте папку; не повторяйте весь пакет.")
        elif action == "contacts_load":
            self.contacts_book = result
            self.contact_exact = set(result.exact_duplicates)
            self.contact_possible = {i for group in result.possible_duplicates for i in group}
            self.contacts_summary.setText(
                f"Карточек: {len(result.cards)} · Точных копий: {len(self.contact_exact)} · "
                f"Карточек с совпадающими номерами: {len(self.contact_possible)}")
            self.render_contacts()
            self.notice.setText("Телефонная книга прочитана. Проверьте контакты и сохраните новую копию.")
        elif action == "contacts_save":
            self.notice.setText(f"VCF сохранён и проверен. Карточек: {result['count']}. Исключено точных копий: {result['removed']}.")
            self.contacts_next.setText(
                "Следующий шаг: с разрешения владельца передайте VCF на новый телефон. "
                "На Android в «Контактах» выберите импорт из файла и нужную учётную запись. "
                "На iPhone откройте VCF-вложение в полученном сообщении и подтвердите импорт. "
                "Проверьте несколько контактов. Программа пока не подтверждает запись в телефонную книгу.")
        elif action=="contacts_prepare":
            self.contact_package=result
            self.contacts_next.setText(f"Копия готова: {result.count} карточек, исключено точных копий: {result.removed}. Подключите другой телефон.")
            self.notice.setText("VCF подготовлен. Импорт ещё не выполнен.")
        elif action=="contacts_handoff_check":
            self.contact_target_verified=True
            p=self.contact_target_package
            self.contact_target_detail.setText(f"Проверено карточек: {result}.\nФайл: {p.path}\nПередайте этот VCF владельцу защищённым способом. На Android импортируйте через Контакты, на iPhone откройте VCF и подтвердите добавление. После импорта экспортируйте VCF целевого телефона для сравнения.")
            self.notice.setText("Копия проверена. Импорт не подтверждён.")
        elif action=="contacts_compare":
            self.contact_compare_result.setText(f"Исходных карточек: {result.source}. В целевом VCF: {result.target}. Точные совпадения: {result.exact}. Исходные карточки с совпадающим номером: {result.phone_candidates}. Совпадение не доказывает новую запись.")
        elif action=="format_check":
            self.format_list.clear()
            for path,info in result:
                self.format_list.addItem(Path(path).name+" — "+info.guidance)
            self.notice.setText("Предварительная оценка по расширению, без проверки устройства.")
        elif action=="format_convert":
            self.format_result.setText(f"Новая копия: {result.destination}\n{size_text(result.size)} · SHA-256: {result.sha256}")
            self.notice.setText("Копия создана и декодируется. Совместимость с конкретным телефоном не проверена.")
        elif action == "screen_start":
            self.screen_running = True
            self.notice.setText("Запуск окна выполнен. Если изображение не появилось, закройте экран и проверьте кабель. "
                                "Для завершения нажмите «Закрыть экран».")
        elif action == "apps_catalog":
            self.apps_catalog = result
            self.render_apps()
            self.notice.setText("Выберите приложения." if result else "Каталог пока пуст. Администратор должен добавить разрешённые APK.")
        elif action == "ipa_inspect":
            names = {"unknown":"нет данных","meets_minimum":"минимальная версия соблюдена",
                     "too_old":"iOS ниже минимальной","declared":"семейство указано",
                     "not_declared":"семейство не указано","local_pass":"локальная проверка пройдена",
                     "local_fail":"локальная проверка не пройдена","absent":"отсутствует",
                     "invalid":"некорректный","unreadable":"не прочитан","expired":"истёк",
                     "bundle_mismatch":"идентификатор не совпадает","decoded_untrusted":"прочитан, доверие не подтверждено",
                     "development_or_adhoc":"профиль со списком устройств",
                     "enterprise_like":"профиль для всех устройств","distribution_unknown":"тип распространения неизвестен",
                     "listed":"устройство указано","not_listed":"устройство не указано",
                     "not_required_by_profile":"список не требуется профилем",
                     "match":"совпадает","mismatch":"не совпадает",
                     "matches_reference":"совпала с введённым эталоном","calculated_only":"вычислена, эталон не задан"}
            n = lambda key: names.get(key,key)
            self.ipa_detail.setText(
                f"Bundle ID: {result.bundle}\nВерсия: {result.version} ({result.build})\n"
                f"Размер: {size_text(result.size)}\nSHA-256: {result.sha256}\n"
                f"Контрольная сумма: {n(result.hash_check)}\n"
                f"Минимальная iOS: {result.minimum_os or 'нет данных'} — {n(result.os_check)}\n"
                f"Семейство: {n(result.family_check)}\nПодпись: {n(result.signature)}\n"
                f"Профиль: {n(result.profile)}\nСрок: {result.expires or 'нет данных'}\n"
                f"Тип: {n(result.profile_scope)}\nУстройство: {n(result.device_check)}\n"
                f"Ожидаемый Bundle ID: {n(result.catalog_check)}\n"
                "Права, установка и запуск не подтверждены.")
            self.notice.setText("Анализ завершён. Установка не выполнялась.")
        elif action == "ios_queue_catalog":
            self.ios_queue_list.clear()
            for p in result:
                item=QListWidgetItem(p.name+" · "+p.version+" ("+p.build+")")
                item.setData(Qt.ItemDataRole.UserRole,p)
                self.ios_queue_list.addItem(item)
            self.notice.setText("Выберите приложения." if result else "Проверенный список пока пуст. Администратор должен добавить пакеты и версии с подтверждённым происхождением.")
        elif action == "ios_queue_check":
            self.ios_queue_baseline = result
            self.render_ios_queue(result)
        elif action=="ios_test_install":
            self.poll_batch()
            self.ios_install_progress.hide()
            self.ios_install_phase.setText("Временный IPA удалён." if result.staging_cleanup=="cleaned" else "Временный IPA может остаться; требуется сверка." if result.staging_cleanup=="retained_or_unknown" else "")
            self.ios_queue_baseline=()
            self.ios_queue_report.setText({"version_observed":"Установщик завершился, точная версия и сборка обнаружены. Владелец должен отдельно проверить запуск.",
                "preexisting":"Приложение уже присутствует. Установка не выполнялась.",
                "uncertain":"Результат неопределён. Проверьте состояние устройства; не повторяйте автоматически."}.get(result.status,"Результат неизвестен."))
            self.notice.setText("Операция завершена. Запуск приложения не подтверждён. Списания нет.")
        elif action=="ios_package_import":
            self.ios_package_report.setText("IPA добавлен в локальную библиотеку: "+result.name+". Это не подтверждение права установки.")
        elif action=="ios_staging_status":
            self.ios_install_phase.setText(("Локальный журнал (наличие файла на телефоне не проверено):\n"+"\n".join(f"{r[0]} · {r[1]} · {r[2]}" for r in result)) if result else "Незавершённых записей для этого устройства в локальном журнале нет.")
        elif action=="ios_package_assess":
            states={"manual":"официальный ручной маршрут","missing_archive":"архив отсутствует","invalid_archive":"ошибка хеша или метаданных","incompatible":"не соответствует версии ОС/семейству","unknown":"совместимость неизвестна","preflight_required":"метаданные подходят; необходим полный preflight","preflight_blocked":"предварительная проверка не пройдена","archive_metadata_only":"только анализ архива"}
            observations={"untested":"не испытано","reported_failure":"сообщалось об ошибке запуска","conflicting_reports":"противоречивые отчёты","reported_launch":"ручной отчёт запуска","version_observed":"наблюдалась точная версия"}
            self.ios_package_report.setText("\n".join(f"{r.package.name} {r.package.version} ({r.package.build}) — {states[r.state]} · минимальная iOS: {r.minimum_os or 'неизвестна'} · {observations[r.observation]}" for r in result))
        elif action=="ios_compat_record":
            names={"version_present":"точная версия присутствует","launch_reported_ok":"запуск подтверждён вручную","launch_reported_failed":"сообщено об ошибке запуска"}
            self.ios_compat_report.setText("Наблюдение сохранено: "+result.product+" · iOS "+result.ios+" · "+names[result.status]+". Не является гарантией совместимости.")
        elif action=="ios_compat_list":
            states={"version_present":"Версия присутствовала","launch_reported_ok":"Запуск подтверждён вручную","launch_reported_failed":"Сообщено об ошибке запуска"}
            self.ios_compat_report.setText("\n".join(f"{r.product} · iOS {r.ios} · {r.method} (заявленный маршрут) · {states[r.status]} · {r.observed_at[:10]}" for r in result) if result else "Наблюдений этой версии пока нет.")
        elif action == "ios_queue_verify":
            self.render_ios_queue(result, final=True)
            self.ios_queue_baseline = ()
            self.notice.setText("Проверено наличие версий. Запуск и работа приложений не подтверждены; списаний нет.")
        elif action == "ios_media_scan":
            self.ios_media_list.clear()
            for entry in result:
                item=QListWidgetItem(entry.path+" · "+size_text(entry.size))
                item.setData(Qt.ItemDataRole.UserRole,entry)
                self.ios_media_list.addItem(item)
            self.notice.setText(f"Найдено: {len(result)} файлов. Выберите нужные." if result else "Доступных файлов DCIM не найдено.")
            self.ios_media_selected()
        elif action == "ios_media_copy":
            self.stop_progress()
            self.ios_media_result=result
            self.ios_media_report.setText(f"Проверено и сохранено: {result.copied} из {len(result.outcomes)}.\nПапка: {result.root or 'не создана'}")
            self.ios_media_list.clear()
            for o in result.outcomes:
                state={"copied":"Готово","failed":"Ошибка","pending":"Не скопировано"}[o.status]
                self.ios_media_list.addItem(state+" — "+o.entry.path)
                self.ios_media_list.item(self.ios_media_list.count()-1).setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.ios_media_scan.setEnabled(True)
            self.notice.setText("Копирование завершено. Проверьте результат." if result.copied==len(result.outcomes) else "Копирование завершено не полностью. Проверьте сохранённые файлы.")
        elif action == "ios_inventory":
            self.ios_inventory_data=result
            self.render_ios_inventory()
            self.notice.setText("Список получен. Данные остаются в текущем сеансе.")
        elif action == "ios_backup_status":
            self.backup_encrypted=result is True
            self.backup_state.setText("Шифрование включено." if result is True else "Шифрование выключено или не подтверждено. Включите его штатно и повторите проверку.")
            self.notice.setText("Проверка состояния завершена.")
        elif action == "ios_migration_check":
            self.stop_progress()
            self.ios_target_verified=False
            self.ios_target_detail.setText(f"Проверено: {result.checked} из {result.total}. Изменено или недоступно: {result.changed}.")
            if result.checked==result.total and not result.cancelled:
                self.ios_target_verified=True
                p=self.ios_target_package
                for entry in p.plan.entries:
                    self.ios_target_files.addItem(entry.source)
                self.ios_target_guide.setText("На Mac откройте перечисленные файлы в Finder и отправьте подходящие фото и видео через «Поделиться → AirDrop» на подтверждённый iPhone. Владелец принимает передачу. Документы переносите штатным способом согласно инструкции Apple. Не синхронизируйте всю медиатеку без проверки последствий. Проверьте файлы вручную на iPhone.\nhttps://support.apple.com/104965")
                self.notice.setText("Копия на ПК проверена. Передача на iPhone ещё не выполнена.")
            else:
                self.notice.setText("Копия не прошла полную проверку. Не начинайте импорт.")
        elif action=="ios_target_scan":
            self.ios_presence_list.clear()
            for entry in result:
                item=QListWidgetItem(entry.path+" · "+size_text(entry.size))
                item.setData(Qt.ItemDataRole.UserRole,entry)
                self.ios_presence_list.addItem(item)
            self.notice.setText("Выберите полученные файлы для сравнения. Читаем содержимое только выбранных файлов подходящего размера.")
        elif action=="ios_target_presence":
            self.stop_progress()
            self.ios_presence_report.setText(f"Совпадений с исходной копией: {result.matched} из {result.expected}. Проверено кандидатов: {result.examined}. Не прочитано: {result.unreadable}."
                + (" Проверка остановлена." if result.cancelled else "")
                +"\nЭто подтверждает наличие совпадающих байтов в выбранных файлах DCIM, а не факт их нового импорта. Изменённый формат может не совпасть.")
            self.notice.setText("Сравнение завершено. Причина появления файлов и работа медиатеки не подтверждены.")
        elif action == "ios_backup_catalog":
            self.backup_list.clear()
            for report in result:
                item=QListWidgetItem(Path(report.root).name+" · "+report.model+" "+report.version)
                item.setData(Qt.ItemDataRole.UserRole,report)
                self.backup_list.addItem(item)
            self.notice.setText(f"Найдено копий этого устройства: {len(result)}.")
        elif action in ("ios_backup_create","ios_backup_verify"):
            self.stop_progress()
            self.batch_progress.hide()
            self.batch_progress_label.hide()
            state=self.render_backup(result)
            if result.root:
                self.backup_list.clear()
                item=QListWidgetItem(Path(result.root).name+" · "+state)
                item.setData(Qt.ItemDataRole.UserRole,result)
                self.backup_list.addItem(item)
                self.backup_list.setCurrentRow(0)
            self.notice.setText(state+". Восстановление не проверено.")
        elif action == "apps_check":
            self.apps_ready = tuple(c.app for c in result if c.status == "ready")
            self.render_app_checks(result)
            self.apps_summary.setText(f"Готово к установке: {len(self.apps_ready)} из {len(result)}")
            self.notice.setText("Проверьте список и подтвердите разрешение владельца.")
        elif action == "apps_install":
            self.stop_progress()
            self.apps_ready = ()
            self.apps_permission.setChecked(False)
            self.render_app_checks(result.outcomes)
            self.apps_summary.setText(f"Установка подтверждена: {result.installed} из {len(result.outcomes)}")
            self.notice.setText("Проверьте запуск приложений на телефоне. Не повторяйте автоматически неподтверждённые установки.")
        self.controls()
