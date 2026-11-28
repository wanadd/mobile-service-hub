"""Source browser and explicitly requested local APK verification; no installs or billing."""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtWidgets import QDialog,QVBoxLayout,QLabel,QLineEdit,QComboBox,QListWidget,QPushButton,QFileDialog,QMessageBox
from PySide6.QtCore import QUrl,Qt,QTimer
from PySide6.QtGui import QDesktopServices
from .android_sources import SOURCES,STORE_DOWNLOAD,REVIEWED,search

class AndroidSourcesDialog(QDialog):
    def __init__(self,parent=None,*,opener=QDesktopServices.openUrl,importer=None):
        super().__init__(parent)
        self.opener=opener
        if importer is None:
            from .apk_batch import import_folder
            importer=import_folder
        self.importer=importer
        self.executor=None
        self.pending=None
        self.timer=QTimer(self);self.timer.setInterval(150);self.timer.timeout.connect(self.poll_import)
        self.setWindowTitle("Android — официальные источники")
        self.resize(560,520)
        box=QVBoxLayout(self)
        info=QLabel(f"Карточки RuStore: {len(SOURCES)} ({REVIEWED}). Это ссылки на магазин, не проверенные APK. Установка через официальный клиент или импорт разрешённого файла администратором. Списание средств не производится.")
        info.setWordWrap(True);info.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(info)
        self.query=QLineEdit();self.query.setPlaceholderText("Название, пакет или категория");box.addWidget(self.query)
        self.category=QComboBox();self.category.addItem("Все категории","")
        for category in sorted({s.category for s in SOURCES}):self.category.addItem(category,category)
        box.addWidget(self.category)
        self.items=QListWidget();box.addWidget(self.items)
        self.open_store=QPushButton("Открыть карточку в RuStore");box.addWidget(self.open_store)
        self.open_publisher=QPushButton("Открыть сайт разработчика");box.addWidget(self.open_publisher)
        self.store_apk=QPushButton("Официальная загрузка RuStore");box.addWidget(self.store_apk)
        self.popular_button=QPushButton("Популярные приложения — бесплатные и платные");box.addWidget(self.popular_button)
        self.popular_button.clicked.connect(self.open_popular)
        self.import_button=QPushButton("Проверить папку APK — до 500 файлов");box.addWidget(self.import_button)
        self.import_status=QLabel();self.import_status.setWordWrap(True);self.import_status.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(self.import_status)
        self.detail=QLabel();self.detail.setWordWrap(True);self.detail.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(self.detail)
        self.query.textChanged.connect(self.render);self.category.currentIndexChanged.connect(self.render)
        self.items.currentRowChanged.connect(self.selected)
        self.open_store.clicked.connect(lambda:self.open_selected(False))
        self.open_publisher.clicked.connect(lambda:self.open_selected(True))
        self.store_apk.clicked.connect(lambda:self.opener(QUrl(STORE_DOWNLOAD)))
        self.import_button.clicked.connect(self.choose_folder)
        self.render()
    def render(self,*_):
        self.rows=search(self.query.text(),self.category.currentData())
        self.items.clear()
        for s in self.rows:self.items.addItem(s.name+" · "+s.category+" · "+s.package)
        self.selected()
    def selected(self,*_):
        i=self.items.currentRow()
        s=self.rows[i] if 0<=i<len(self.rows) else None
        self.open_store.setEnabled(s is not None)
        self.open_publisher.setEnabled(bool(s and s.publisher_page))
        self.detail.setText(s.url if s else f"Найдено: {len(self.rows)}")
    def open_selected(self,publisher):
        i=self.items.currentRow()
        if not 0<=i<len(self.rows):return
        s=self.rows[i]
        url=s.publisher_page if publisher else s.url
        if url:self.opener(QUrl(url))
    def open_popular(self):
        if self.pending is not None:return
        from .popular_dialog import PopularDialog
        PopularDialog(self).exec()
    def choose_folder(self):
        if self.pending is not None:return
        directory=QFileDialog.getExistingDirectory(self,"Выберите папку с разрешёнными APK")
        if not directory:return
        if QMessageBox.question(self,"Проверка APK","Скопировать APK из выбранной папки в локальный архив и проверить подписи? Установка, отправка на сервер и коммерческий допуск не выполняются.",QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        self.start_import(directory)
    def start_import(self,directory):
        if self.pending is not None:return
        from .station_config import config_dir
        self.import_button.setEnabled(False)
        self.import_status.setText("Проверка APK выполняется. Не отключайте компьютер.")
        self.executor=ThreadPoolExecutor(max_workers=1)
        self.pending=self.executor.submit(self.importer,directory,config_dir()/"apk-intake",confirmed=True)
        self.timer.start()
    def poll_import(self):
        if self.pending is None or not self.pending.done():return
        self.timer.stop()
        try:
            result=self.pending.result()
            self.import_status.setText(f"Проверено {result['verified']} из {result['requested']}. Файлы в локальном архиве. Коммерческий допуск не выдан.")
        except Exception:
            self.import_status.setText("Импорт не завершён. Проверьте папку, свободное место и наличие Android SDK (apksigner, apkanalyzer).")
        finally:
            self.pending=None
            self.executor.shutdown(wait=True);self.executor=None
            self.import_button.setEnabled(True)
    def reject(self):
        if self.pending is not None:return
        super().reject()
    def closeEvent(self,event):
        if self.pending is not None:event.ignore()
        else:super().closeEvent(event)
