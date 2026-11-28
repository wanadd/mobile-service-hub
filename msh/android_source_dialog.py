"""Read-only source browser, no automated installs, downloads or billing."""
from PySide6.QtWidgets import QDialog,QVBoxLayout,QLabel,QLineEdit,QComboBox,QListWidget,QPushButton
from PySide6.QtCore import QUrl,Qt
from PySide6.QtGui import QDesktopServices
from .android_sources import SOURCES,STORE_DOWNLOAD,REVIEWED,search

class AndroidSourcesDialog(QDialog):
    def __init__(self,parent=None,*,opener=QDesktopServices.openUrl):
        super().__init__(parent)
        self.opener=opener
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
        self.detail=QLabel();self.detail.setWordWrap(True);self.detail.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(self.detail)
        self.query.textChanged.connect(self.render);self.category.currentIndexChanged.connect(self.render)
        self.items.currentRowChanged.connect(self.selected)
        self.open_store.clicked.connect(lambda:self.open_selected(False))
        self.open_publisher.clicked.connect(lambda:self.open_selected(True))
        self.store_apk.clicked.connect(lambda:self.opener(QUrl(STORE_DOWNLOAD)))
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
