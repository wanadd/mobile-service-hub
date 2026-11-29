"""Packaged desktop entry: local station configuration, tool check and updater."""
import sys
import os
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtWidgets import (QApplication,QDialog,QVBoxLayout,QLabel,QLineEdit,
    QComboBox,QPushButton,QFileDialog,QMessageBox)
from PySide6.QtCore import Qt,QTimer
from .station_config import config_dir,load,save,validate,diagnostics,TOOLS,Settings
from .release import VERSION,check,stage_verified,version
from .release_trust import MANIFEST_URL,PUBLIC_KEY_HEX,SIGNER_SHA256
from .connection_wizard import ConnectionWizard,STYLE,label
from .billing import Billing
from .staff_client import configured,login,provision,check_station
from .windows_usb import scan as usb_scan,guidance as usb_guidance,APPLE_HELP,ANDROID_HELP,GOOGLE_HELP
import sqlite3

STATION_STATUS={"authorized":"Станция подтверждена сервером.","denied":"Станция не авторизована: проверьте токен, отзыв или отключение организации.","unsupported":"Сервер не поддерживает проверку станции. Обновите сервер.","limited":"Слишком много запросов. Повторите позже.","unavailable":"Сервер временно недоступен.","server_error":"Ошибка сервера.","tls_error":"Сертификат HTTPS не подтверждён. Обратитесь к администратору.","timeout":"Сервер не ответил вовремя.","unreachable":"Не удалось подключиться. Проверьте сеть и адрес.","invalid":"Некорректные настройки или ответ сервера."}

class Setup(QDialog):
    def __init__(self,root,*,updater=check,stager=stage_verified,enable_updates=True,station_checker=check_station):
        super().__init__()
        self.root=Path(root)
        self.updater=updater;self.stager=stager
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.pending=None;self.release=None;self.billing=None
        self.usb_report={"status":"not_checked"}
        self.provision_error=False
        self.station_checker=station_checker;self.station_report={"status":"not_checked"};self.replacing=False
        try:self.provisioned=configured(self.root)
        except (ValueError,OSError):self.provisioned=None;self.provision_error=True
        self.setWindowTitle("Mobile Service Hub "+VERSION)
        self.setMinimumWidth(550);self.setStyleSheet(STYLE)
        box=QVBoxLayout(self)
        box.addWidget(label("Настройка рабочего места","heading"))
        box.addWidget(label("Вход продавца по персональному коду. Токен станции настраивает администратор один раз."))
        self.mode=QComboBox()
        self.mode.addItem("Коммерческий учёт","commercial")
        self.mode.addItem("Автономный тестовый режим (без учёта)","standalone")
        box.addWidget(self.mode)
        self.url=QLineEdit();self.url.setPlaceholderText("https://server.example.com")
        box.addWidget(self.url)
        self.token=QLineEdit();self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Токен рабочего места")
        box.addWidget(self.token)
        self.provision_button=QPushButton("Настроить рабочее место (администратор)")
        self.provision_button.clicked.connect(self.provision_station)
        box.addWidget(self.provision_button)
        self.station_check=QPushButton("Проверить связь и доступ станции")
        self.station_check.clicked.connect(self.check_connection);box.addWidget(self.station_check)
        self.replace_button=QPushButton("Заменить токен станции (администратор)")
        self.replace_button.clicked.connect(self.replace_station);box.addWidget(self.replace_button)
        self.replace_button.hide()
        self.code=QLineEdit()
        self.code.setEchoMode(QLineEdit.EchoMode.Password)
        self.code.setMaxLength(12)
        self.code.setPlaceholderText("Персональный код продавца (12 цифр)")
        box.addWidget(self.code)
        self.status=label("");box.addWidget(self.status)
        self.tools=label("");box.addWidget(self.tools)
        self.refresh=QPushButton("Проверить системные инструменты");box.addWidget(self.refresh)
        self.refresh.clicked.connect(self.refresh_tools)
        self.popular_button=QPushButton("Каталог популярных приложений Android и iPhone")
        box.addWidget(self.popular_button);self.popular_button.clicked.connect(self.open_popular)
        self.usb_button=QPushButton("Диагностика USB и драйверов Windows")
        box.addWidget(self.usb_button);self.usb_button.clicked.connect(self.check_usb)
        self.usb_button.setVisible(sys.platform=="win32")
        self.usb_status=label("");box.addWidget(self.usb_status)
        self.usb_status.setVisible(sys.platform=="win32")
        if sys.platform=="win32":
            links=QLabel(f'<a href="{APPLE_HELP}">Apple: подключение</a> · <a href="{ANDROID_HELP}">Android: драйверы производителей</a> · <a href="{GOOGLE_HELP}">Google USB</a>')
            links.setOpenExternalLinks(True);links.setWordWrap(True);box.addWidget(links)
        self.report=QPushButton("Сохранить технический отчёт");box.addWidget(self.report)
        self.report.clicked.connect(self.save_report)
        self.update_status=label("");box.addWidget(self.update_status)
        self.update_button=QPushButton("Проверить обновления");box.addWidget(self.update_button)
        self.download=QPushButton("Скачать проверенный установщик");box.addWidget(self.download)
        self.download.setEnabled(False)
        self.update_button.clicked.connect(self.check_update);self.download.clicked.connect(self.download_update)
        self.start=QPushButton("Продолжить к подключению телефона");self.start.setObjectName("primary")
        box.addWidget(self.start);self.start.clicked.connect(self.start_session)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        try:
            s=load(self.root/"station.json")
        except (OSError,ValueError):
            s=Settings();self.status.setText("Настройки повреждены. Укажите сервер заново.")
        self.mode.setCurrentIndex(self.mode.findData(s.mode));self.url.setText(s.url)
        if self.provisioned:
            self.mode.setCurrentIndex(self.mode.findData("commercial"))
            self.url.setText(self.provisioned[0])
            self.mode.setEnabled(False);self.url.setReadOnly(True);self.token.hide()
            self.provision_button.hide()
            self.replace_button.show()
        elif self.provision_error:
            self.mode.setCurrentIndex(self.mode.findData("commercial"))
            self.mode.setEnabled(False)
        self.mode_changed();self.refresh_tools()
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(100)
        self.update_configured=bool(enable_updates and MANIFEST_URL and len(PUBLIC_KEY_HEX)==64 and len(SIGNER_SHA256)==64 and sys.platform=="win32")
        self.update_button.setEnabled(self.update_configured)
        if self.update_configured:
            QTimer.singleShot(0,self.check_update)
        else:
            self.update_status.setText("Обновления отключены: нет утверждённого ключа, адреса релиза, сертификата издателя или это не Windows.")
    def mode_changed(self,*_):
        commercial=self.mode.currentData()=="commercial"
        self.url.setEnabled(commercial);self.token.setEnabled(commercial)
        self.code.setEnabled(commercial)
        self.provision_button.setEnabled(commercial and (not self.provisioned or self.replacing))
        self.station_check.setEnabled(commercial)
        if not commercial:self.token.clear()
        if not commercial:self.code.clear()
    def provision_station(self):
        if self.pending or (self.provisioned and not self.replacing):return
        try:
            url=validate("commercial",self.url.text()).url;token=self.token.text().strip()
            if self.provisioned and url!=self.provisioned[0]:raise ValueError("Server change requires separate setup")
            self.busy(True);self.status.setText("Проверяем выданный токен на сервере…")
            self.pending=("provision",self.pool.submit(lambda:(url,token,self.station_checker(url,token))))
        except (ValueError,OSError,RuntimeError):
            self.status.setText("Проверьте адрес сервера и токен станции.")
    def replace_station(self):
        if self.pending or not self.provisioned:return
        if self.replacing:
            self.replacing=False;self.token.clear();self.token.hide();self.provision_button.hide();self.replace_button.setText("Заменить токен станции (администратор)");self.start.setEnabled(True);return
        self.replacing=True;self.token.clear();self.token.show();self.provision_button.show();self.provision_button.setEnabled(True)
        self.replace_button.setText("Отменить замену токена");self.start.setEnabled(False)
        self.status.setText("Введите новый токен этого сервера. Старые настройки сохранятся до подтверждения.")
    def check_connection(self):
        if self.pending or self.mode.currentData()!="commercial":return
        try:
            url=validate("commercial",self.url.text()).url
            token=self.provisioned[1] if self.provisioned and not self.replacing else self.token.text().strip()
            self.busy(True);self.status.setText("Проверяем связь и доступ станции…")
            self.pending=("station_check",self.pool.submit(self.station_checker,url,token))
        except (ValueError,OSError):self.status.setText(STATION_STATUS["invalid"])
    def show_station_result(self,result):
        status=result.get("status","invalid");self.station_report={"status":status if status in STATION_STATUS else "invalid"}
        self.status.setText(STATION_STATUS.get(status,STATION_STATUS["invalid"]))
        if status=="authorized":
            r=result["identity"];self.status.setText(STATION_STATUS[status]+"\n"+r["organization"]+" / "+r["store"]+" / "+r["station"])
    def refresh_tools(self):
        d=diagnostics()
        missing=[name for name,ok in d["tools"].items() if not ok]
        self.tools.setText("Инструменты в PATH: "+str(len(TOOLS)-len(missing))+" из "+str(len(TOOLS))+
            (". Не найдены: "+", ".join(missing) if missing else ". Все обнаружены.")+
            ("\nНа Windows недоступны некоторые функции iOS, проверка IPA и конвертация изображений." if d["mac_only"] else ""))
    def save_report(self):
        path,_=QFileDialog.getSaveFileName(self,"Сохранить технический отчёт","msh-diagnostics.json","JSON (*.json)")
        if not path:return
        try:
            data={"version":VERSION,**diagnostics(),"windows_usb":self.usb_report,"station_connection":self.station_report}
            with Path(path).open("x",encoding="utf-8") as f:
                json.dump(data,f,ensure_ascii=False,indent=2)
            self.status.setText("Отчёт сохранён. Без токенов, серийных номеров и данных телефонов.")
        except OSError:
            self.status.setText("Не удалось сохранить отчёт. Выберите новое имя.")
    def busy(self,value):
        self.start.setEnabled(not value and not self.replacing)
        self.update_button.setEnabled(not value and self.update_configured)
        self.download.setEnabled(not value and self.release is not None)
        self.usb_button.setEnabled(not value)
        self.provision_button.setEnabled(not value and (not self.provisioned or self.replacing) and self.mode.currentData()=="commercial")
        self.station_check.setEnabled(not value and self.mode.currentData()=="commercial")
        self.replace_button.setEnabled(not value)
        self.mode.setEnabled(not value and not self.provisioned and not self.provision_error)
        self.url.setEnabled(not value and self.mode.currentData()=="commercial")
        self.token.setEnabled(not value and self.mode.currentData()=="commercial")
        self.code.setEnabled(not value and self.mode.currentData()=="commercial")
    def open_popular(self):
        if self.pending:return
        from .popular_dialog import PopularDialog
        dialog=PopularDialog(self)
        try:dialog.exec()
        finally:dialog.deleteLater()
    def check_usb(self):
        if self.pending or sys.platform!="win32":return
        self.busy(True);self.usb_status.setText("Проверяем USB-интерфейсы и состояние драйверов…")
        self.pending=("usb",self.pool.submit(usb_scan))
    def check_update(self):
        if self.pending or not self.update_configured:return
        self.release=None;self.busy(True)
        self.update_status.setText("Проверка подписи релиза…")
        try:
            key=bytes.fromhex(PUBLIC_KEY_HEX)
            floor=self.root/"release-floor.txt"
            if floor.is_symlink() or (floor.exists() and (not floor.is_file() or floor.stat().st_size>=64)):
                raise ValueError("Invalid release floor")
            minimum=floor.read_text(encoding="ascii").strip() if floor.is_file() else None
            self.pending=("check",self.pool.submit(self.updater,MANIFEST_URL,key,minimum=minimum))
        except (ValueError,OSError):
            self.update_status.setText("Конфигурация обновлений недействительна.");self.busy(False)
    def download_update(self):
        if self.pending or self.release is None:return
        directory=QFileDialog.getExistingDirectory(self,"Куда сохранить установщик")
        if not directory:return
        if QMessageBox.question(self,"Загрузка обновления","Скачать подписанный релиз? Запуск установщика выполняется вручную после проверки.",QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return
        self.busy(True)
        self.pending=("download",self.pool.submit(self.stager,self.release,directory,owner_confirmed=True,
            manifest_url=MANIFEST_URL,public_key=bytes.fromhex(PUBLIC_KEY_HEX),signer_pin=SIGNER_SHA256))
        self.update_status.setText("Проверка манифеста, SHA-256 и подписи издателя…")
    def poll(self):
        if not self.pending:return
        kind,f=self.pending
        if not f.done():return
        self.pending=None
        try:
            result=f.result()
            if kind in ("station_check","provision"):
                if kind=="station_check":self.show_station_result(result)
                else:
                    url,token,report=result;self.show_station_result(report)
                    if report["status"]=="authorized":
                        r=report["identity"]
                        dialog=QMessageBox(self);dialog.setWindowTitle("Подтвердите рабочее место");dialog.setTextFormat(Qt.TextFormat.PlainText)
                        dialog.setText("Организация: "+r["organization"]+"\nМагазин: "+r["store"]+"\nСтанция: "+r["station"]+"\n\nСохранить этот токен для текущего пользователя ОС? Старые операции не удаляются.")
                        dialog.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No);dialog.setDefaultButton(QMessageBox.StandardButton.No)
                        if dialog.exec()==QMessageBox.StandardButton.Yes:
                            provision(self.root,url,token);self.provisioned=configured(self.root);self.provision_error=False;self.replacing=False
                            self.token.clear();self.token.hide();self.provision_button.hide();self.replace_button.show();self.replace_button.setText("Заменить токен станции (администратор)")
                            self.mode.setEnabled(False);self.url.setReadOnly(True);self.url.setText(self.provisioned[0]);self.status.setText("Рабочее место настроено. Введите код продавца.")
                        else:self.status.setText("Настройки не изменены.")
                self.busy(False);return
            if kind=="usb":
                self.usb_report=result
                self.usb_status.setText(usb_guidance(result))
                self.busy(False)
                return
            if kind=="seller_login":
                s,identity=result
                session=identity.pop("session")
                self.billing=Billing(s.url,session,self.root/"billing.sqlite3",seller=identity)
                save(self.root/"station.json",s)
                self.token.clear();self.code.clear()
                self.accept()
                return
            if kind=="check":
                self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
                # The floor is a local anti-rollback preference, not a protected counter.
                p=self.root/"release-floor.txt"
                if p.is_symlink():raise ValueError("Unsafe floor")
                from .station_config import atomic_text
                atomic_text(p,result.version)
                if version(result.version)>version(VERSION):
                    self.release=result;self.update_status.setText("Доступна версия "+result.version+". Подпись манифеста проверена.")
                else:self.update_status.setText("Установлена актуальная версия по подписанному манифесту.")
            else:
                self.update_status.setText("Файл проверен и сохранён: "+str(result)+"\nЗакройте программу и установите обновление вручную.")
        except Exception:
            if kind in ("station_check","provision"):self.station_report={"status":"invalid"};self.status.setText("Проверка или сохранение станции не подтверждены. Настройки проверьте повторно.")
            elif kind=="seller_login":self.status.setText("Вход не подтверждён. Проверьте код, доступ станции или ограничение попыток.")
            elif kind=="usb":
                self.usb_report={"status":"unknown"};self.usb_status.setText(usb_guidance(self.usb_report))
            else:self.update_status.setText("Обновление не подтверждено. Установка не выполнялась.")
        self.busy(False)
    def start_session(self):
        if self.pending or self.replacing:return
        if self.provision_error:
            self.status.setText("Настройки станции повреждены. Администратор должен настроить станцию повторно.")
            return
        try:
            s=validate(self.mode.currentData(),self.url.text())
            if s.mode=="commercial":
                token=self.provisioned[1] if self.provisioned else self.token.text().strip()
                if not token or len(token)>200 or not token.isascii() or any(ord(c)<=32 for c in token):
                    raise ValueError("Token required")
                code=self.code.text().strip()
                self.code.clear()
                self.busy(True)
                self.status.setText("Проверяем персональный код…")
                self.pending=("seller_login",self.pool.submit(lambda:(s,login(s.url,token,code))))
                return
            else:self.billing=None
            save(self.root/"station.json",s)
            self.token.clear()
            self.accept()
        except (ValueError,OSError,RuntimeError,sqlite3.Error):
            self.status.setText("Проверьте адрес сервера, настройку станции и код продавца.")
    def done(self,result):
        if self.pending:
            self.status.setText("Дождитесь завершения текущей проверки или загрузки.")
            return
        self.timer.stop();self.pool.shutdown(wait=False,cancel_futures=True)
        super().done(result)

def main():
    if len(sys.argv)>1 and sys.argv[1]=="--native-install-worker":
        from .ios_native_worker import main as native_install_main
        return native_install_main(sys.argv[2:])
    if len(sys.argv)>1 and sys.argv[1]=="--native-inventory-worker":
        from .ios_native_inventory import main as native_main
        return native_main(sys.argv[2:])
    if len(sys.argv)==3 and sys.argv[1]=="--station-smoke-report":
        from .station_smoke import run as station_smoke
        station_smoke(Path(sys.argv[2]))
        return 0
    if "--smoke-test" in sys.argv:
        from .ios_catalog import load as load_ios
        from .app_catalog import load_catalog,CATALOG_PATH
        from .ios_install import load_packages
        print(json.dumps({"version":VERSION,"ios_apps":len(load_ios()),"android_apps":len(load_catalog(CATALOG_PATH)),"ios_packages":len(load_packages())}))
        return 0
    app=QApplication(sys.argv)
    root=config_dir()
    setup=Setup(root)
    if setup.exec()!=QDialog.DialogCode.Accepted:return 0
    # Never pass a new station credential to native subprocesses via environment.
    for key in ("MSH_TOKEN","MSH_BILLING_MODE"):
        os.environ.pop(key,None)
    window=ConnectionWizard(billing=setup.billing)
    window.setWindowTitle("Mobile Service Hub "+VERSION)
    window.show()
    result=app.exec()
    if setup.billing:
        try:setup.billing.logout()
        except Exception:pass
    return result

if __name__=="__main__":
    sys.exit(main())
