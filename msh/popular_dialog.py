"""Offline public catalog UI; no installation, account access or purchase."""
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QComboBox,QListWidget,QListWidgetItem,QPushButton
from PySide6.QtCore import QUrl,Qt
from PySide6.QtGui import QDesktopServices
from .popular_catalog import load,search,rustore_chart,RUSTORE_CATEGORIES,LABELS

STORES={"rustore":"RuStore","google":"Google Play","apple":"App Store"}

class PopularDialog(QDialog):
    def __init__(self,parent=None,*,opener=QDesktopServices.openUrl,apps=None):
        super().__init__(parent)
        self.opener=opener
        self.apps=load() if apps is None else tuple(apps)
        self.setWindowTitle("Популярные приложения — Android и iPhone")
        self.resize(760,620)
        box=QVBoxLayout(self)
        info=QLabel("Справочник официальных магазинов (регион Россия). Цена относится к загрузке, не к подписке и не к услугам MSH. Карточка не означает наличие APK/IPA или разрешение на установку.")
        info.setWordWrap(True);info.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(info)
        self.query=QLineEdit();self.query.setPlaceholderText("Название или идентификатор");box.addWidget(self.query)
        filters=QHBoxLayout()
        self.store=QComboBox();self.store.addItem("Все магазины","")
        for key,name in STORES.items():self.store.addItem(name,key)
        filters.addWidget(self.store)
        self.category=QComboBox();self.category.addItem("Все категории","")
        for name in sorted({a.category for a in self.apps}):self.category.addItem(name,name)
        filters.addWidget(self.category)
        self.price=QComboBox();self.price.addItem("Любая цена","")
        for key,name in LABELS.items():self.price.addItem(name,key)
        filters.addWidget(self.price);box.addLayout(filters)
        self.count=QLabel();box.addWidget(self.count)
        self.items=QListWidget();box.addWidget(self.items)
        self.detail=QLabel();self.detail.setWordWrap(True);self.detail.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(self.detail)
        self.open_button=QPushButton("Открыть официальную карточку");box.addWidget(self.open_button)
        charts=QHBoxLayout()
        self.chart_category=QComboBox()
        for name in RUSTORE_CATEGORIES:self.chart_category.addItem(name,name)
        charts.addWidget(self.chart_category)
        for mode,name in (("free","RuStore: бесплатные"),("paid","RuStore: платные")):
            button=QPushButton(name);button.clicked.connect(lambda checked=False,m=mode:self.opener(QUrl(rustore_chart(self.chart_category.currentData(),m))));charts.addWidget(button)
        box.addLayout(charts)
        self.query.textChanged.connect(self.render)
        for field in (self.store,self.category,self.price):field.currentIndexChanged.connect(self.render)
        self.items.currentRowChanged.connect(self.selected);self.open_button.clicked.connect(self.open_selected)
        self.render()
    def render(self,*_):
        self.rows=search(self.apps,self.query.text(),self.store.currentData(),self.category.currentData(),self.price.currentData())
        self.items.clear()
        for a in self.rows:
            price=(a.amount+" "+a.currency) if a.pricing=="paid" else LABELS[a.pricing]
            self.items.addItem(f"{a.name} · {STORES[a.store]} · {price}")
        self.count.setText(f"Карточек в выборке: {len(self.rows)}")
        self.selected()
    def selected(self,*_):
        i=self.items.currentRow();self.open_button.setEnabled(0<=i<len(self.rows))
        if not 0<=i<len(self.rows):self.detail.clear();return
        a=self.rows[i]
        self.detail.setText(a.category+" · "+LABELS[a.pricing]+(f" · {a.amount} {a.currency}" if a.pricing=="paid" else "")+(f" · Место в категории: {a.rank}" if a.rank else "")+"\n"+a.url+"\nПокупки внутри приложения и подписки: уточнить у издателя. Платная загрузка — только с лицензией владельца.")
    def open_selected(self):
        i=self.items.currentRow()
        if 0<=i<len(self.rows):self.opener(QUrl(self.rows[i].url))
