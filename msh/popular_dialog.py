"""Offline public catalog UI; no installation, account access or purchase."""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QComboBox,QListWidget,QPushButton,QCheckBox
from PySide6.QtCore import QUrl,Qt,QTimer
from PySide6.QtGui import QDesktopServices
from .popular_catalog import load,search,rustore_chart,RUSTORE_CATEGORIES,LABELS,archive_index,archive_versions

STORES={"rustore":"RuStore","google":"Google Play","apple":"App Store","fdroid":"F-Droid"}

class PopularDialog(QDialog):
    def __init__(self,parent=None,*,opener=QDesktopServices.openUrl,apps=None,scanner=None):
        super().__init__(parent)
        self.opener=opener
        self.apps=load() if apps is None else tuple(apps)
        if scanner is None:
            from .apk_inventory import inventory
            from .station_config import config_dir
            scanner=lambda:inventory(config_dir()/"apk-intake")
        self.scanner=scanner;self.index=None;self.pending=None;self.executor=None
        self.timer=QTimer(self);self.timer.setInterval(150);self.timer.timeout.connect(self.poll_archive)
        self.setWindowTitle("Популярные приложения — Android и iPhone")
        self.resize(760,620)
        box=QVBoxLayout(self)
        info=QLabel("Справочник магазинов (регион Россия) и подборка F-Droid. Цена относится к загрузке, не к подписке и не к услугам MSH. Карточка не означает наличие APK/IPA или разрешение на установку.")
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
        archive=QHBoxLayout()
        self.scan_button=QPushButton("Проверить локальный APK-архив");archive.addWidget(self.scan_button)
        self.local_only=QCheckBox("Только совпадения APK");self.local_only.setEnabled(False);archive.addWidget(self.local_only)
        box.addLayout(archive)
        self.archive_status=QLabel("Локальный архив ещё не проверен.");self.archive_status.setWordWrap(True);box.addWidget(self.archive_status)
        self.count=QLabel();box.addWidget(self.count)
        self.items=QListWidget();box.addWidget(self.items)
        self.detail=QLabel();self.detail.setWordWrap(True);self.detail.setTextFormat(Qt.TextFormat.PlainText);box.addWidget(self.detail)
        self.open_button=QPushButton("Открыть официальную карточку");box.addWidget(self.open_button)
        charts=QHBoxLayout()
        self.chart_category=QComboBox()
        for name in RUSTORE_CATEGORIES:self.chart_category.addItem(name,name)
        charts.addWidget(self.chart_category)
        for slot,name in ((self.open_free_chart,"RuStore: бесплатные"),(self.open_paid_chart,"RuStore: платные")):
            button=QPushButton(name);button.clicked.connect(slot);charts.addWidget(button)
        box.addLayout(charts)
        self.query.textChanged.connect(self.render)
        for field in (self.store,self.category,self.price):field.currentIndexChanged.connect(self.render)
        self.local_only.toggled.connect(self.render);self.scan_button.clicked.connect(self.start_archive)
        self.items.currentRowChanged.connect(self.selected);self.open_button.clicked.connect(self.open_selected)
        self.render()
    def render(self,*_):
        self.rows=search(self.apps,self.query.text(),self.store.currentData(),self.category.currentData(),self.price.currentData())
        if self.local_only.isChecked():self.rows=tuple(a for a in self.rows if archive_versions(a,self.index or {}))
        self.items.clear()
        for a in self.rows:
            price=(a.amount+" "+a.currency) if a.pricing=="paid" else LABELS[a.pricing]
            match=" · APK: ID совпадает" if archive_versions(a,self.index or {}) else ""
            self.items.addItem(f"{a.name} · {STORES[a.store]} · {price}{match}")
        self.count.setText(f"Карточек в выборке: {len(self.rows)}")
        self.selected()
    def selected(self,*_):
        i=self.items.currentRow();self.open_button.setEnabled(0<=i<len(self.rows))
        if not 0<=i<len(self.rows):self.detail.clear();return
        a=self.rows[i]
        versions=archive_versions(a,self.index or {})
        local=""
        if versions:local="\nСовпадает Android ID; versionCode: "+", ".join(map(str,versions[:8]))+". Хеш проверен. Источник этой сборки, права и допуск к установке не подтверждены."
        self.detail.setText(a.category+" · "+LABELS[a.pricing]+(f" · {a.amount} {a.currency}" if a.pricing=="paid" else "")+(f" · Место в категории: {a.rank}" if a.rank else "")+"\n"+a.url+"\nПокупки внутри приложения и подписки: уточнить у издателя. Платная загрузка — только с лицензией владельца."+local)
    def open_selected(self):
        i=self.items.currentRow()
        if 0<=i<len(self.rows):self.opener(QUrl(self.rows[i].url))

    def open_free_chart(self):self.opener(QUrl(rustore_chart(self.chart_category.currentData(),"free")))
    def open_paid_chart(self):self.opener(QUrl(rustore_chart(self.chart_category.currentData(),"paid")))

    def start_archive(self):
        if self.pending is not None:return
        self.index=None;self.local_only.setChecked(False);self.local_only.setEnabled(False)
        self.scan_button.setEnabled(False);self.archive_status.setText("Проверяются хеши локальных APK…")
        self.render()
        self.executor=ThreadPoolExecutor(max_workers=1);self.pending=self.executor.submit(self.scanner);self.timer.start()

    def poll_archive(self):
        if self.pending is None or not self.pending.done():return
        self.timer.stop()
        try:
            report=self.pending.result();self.index=archive_index(report)
            self.archive_status.setText(f"Проверено файлов: {report['verified']} из {report['requested']}. Совпадение ID не означает допуск.")
            self.local_only.setEnabled(True)
        except Exception:
            self.index=None;self.archive_status.setText("Архив не проверен. Проверьте локальную папку и повторите.")
        finally:
            self.pending=None;self.executor.shutdown(wait=True);self.executor=None
            self.scan_button.setEnabled(True);self.render()

    def reject(self):
        if self.pending is None:super().reject()

    def done(self,result):
        if self.pending is not None:return
        self.timer.stop();super().done(result)

    def closeEvent(self,event):
        if self.pending is not None:event.ignore()
        else:super().closeEvent(event)
