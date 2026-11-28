"""Desktop entry point: guided, local-only device connection."""
import sys
import os
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                               QLabel, QPushButton, QComboBox, QCheckBox,
                               QProgressBar, QScrollArea, QFrame, QMessageBox)
from .connection import APPLE, BRANDS, Status, steps, probe, can_finish
from .service_panel import ServicePanel
from .workbench import ServiceSession, ConnectionLost, friendly_error
from .migration import from_export, from_ios_export
from .contact_migration import ContactPackage
from .android import AndroidError
from .screen import ScreenController
from .billing import Billing,Billed,BillingError,PAID_ACTIONS,scope
from . import distribution_client
from .staff import ACTIVITIES

STYLE = """
QWidget { background: #f4f6f8; color: #152b35; font-size: 15px; }
QFrame#panel { background: white; border: 1px solid #dbe4e7; border-radius: 16px; }
QLabel, QCheckBox { background: transparent; }
QLabel#brand { color: #365a60; font-weight: 700; font-size: 13px; }
QLabel#heading { font-size: 29px; font-weight: 700; }
QLabel#stepTitle { font-size: 23px; font-weight: 700; }
QLabel#muted { color: #49636a; }
QFrame#status { background: #eaf2f3; border-radius: 10px; }
QPushButton { background: white; border: 1px solid #aebfc3; border-radius: 8px; min-height: 44px; padding: 0 14px; font-weight: 600; }
QPushButton#primary { background: #075f67; color: white; border: 1px solid #075f67; }
QPushButton:disabled { color: #6b7c80; background: #e6ebed; border-color: #d6dfe1; }
QPushButton:focus, QComboBox:focus, QCheckBox:focus { border: 2px solid #087e91; }
QComboBox { background: white; border: 1px solid #9aafb4; border-radius: 8px; min-height: 44px; padding: 0 12px; }
QProgressBar { border: none; border-radius: 4px; background: #dce6e8; max-height: 8px; }
QProgressBar::chunk { background: #087b83; border-radius: 4px; }
"""


def label(text="", name=""):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    if name:
        item.setObjectName(name)
    return item


class ConnectionWizard(QWidget):
    def __init__(self, checker=probe, auto_poll=True, session_factory=ServiceSession, screen_controller=None,billing=None):
        super().__init__()
        self.checker = checker
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.pending = None
        self.action_pending = None
        self.heartbeat_pending=None
        self.next_heartbeat=0.0
        self.session_factory = session_factory
        self.billing_enabled=billing is not None or os.getenv("MSH_BILLING_MODE")=="1"
        self.billing=billing
        if self.billing_enabled and billing is None:
            try:
                self.billing=Billing(os.getenv("MSH_URL","http://127.0.0.1:8770"),os.getenv("MSH_TOKEN",""),
                    os.getenv("MSH_BILLING_JOURNAL",str(Path.home()/".mobile-service-hub"/"billing.sqlite3")))
            except (ValueError,OSError,BillingError):
                self.billing=None
        self.screen_controller = screen_controller or ScreenController()
        self.generation = 0
        self.brand = None
        self.index = 0
        self.status = Status("waiting", "", "")
        self.accepted = None
        self.migration_pending = None
        self.auto_poll = auto_poll
        self.setWindowTitle("Mobile Service Hub — Подключение телефона")
        self.resize(760, 720)
        self.setMinimumSize(480, 540)
        self.setStyleSheet(STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        page = QWidget()
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(16)
        layout.addWidget(label("MOBILE SERVICE HUB  /  ПОДКЛЮЧЕНИЕ", "brand"))
        self.heading = label("Подключим телефон", "heading")
        layout.addWidget(self.heading)
        self.intro = label("Не нужен опыт. Покажем, куда нажать на телефоне, и сами проверим подключение.", "muted")
        layout.addWidget(self.intro)
        panel = QFrame()
        panel.setObjectName("panel")
        content = QVBoxLayout(panel)
        content.setContentsMargins(24, 24, 24, 24)
        content.setSpacing(14)
        layout.addWidget(panel)
        self.choose_text = label("Какой телефон вы хотите подключить?", "stepTitle")
        content.addWidget(self.choose_text)
        self.selector = QComboBox()
        self.selector.addItem("Выберите производителя")
        self.selector.addItems(BRANDS)
        self.selector.setAccessibleName("Производитель телефона")
        content.addWidget(self.selector)
        self.start = QPushButton("Показать инструкцию")
        self.start.setObjectName("primary")
        self.start.setEnabled(False)
        content.addWidget(self.start)
        self.selector.currentIndexChanged.connect(lambda i: self.start.setEnabled(i > 0))
        self.start.clicked.connect(self.begin)
        self.cancel_migration = QPushButton("Отменить перенос (копия останется на ПК)")
        self.cancel_migration.clicked.connect(self.reset)
        content.addWidget(self.cancel_migration)
        self.step_count = label("", "muted")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.step_title = label("", "stepTitle")
        self.step_detail = label()
        self.step_hint = label("", "muted")
        self.confirm = QCheckBox("Телефон верный. Владелец согласен.")
        self.confirm.setAccessibleName("Подтверждение согласия владельца")
        self.confirm.toggled.connect(self.refresh_controls)
        self.state_box = QFrame()
        self.state_box.setObjectName("status")
        state_layout = QVBoxLayout(self.state_box)
        state_layout.setContentsMargins(14, 14, 14, 14)
        self.state_title = label()
        self.state_title.setStyleSheet("font-weight: 700;")
        self.state_detail = label()
        state_layout.addWidget(self.state_title)
        state_layout.addWidget(self.state_detail)
        self.recheck = QPushButton("Проверить снова")
        self.recheck.clicked.connect(self.request_check)
        nav = QWidget()
        nav_layout = QHBoxLayout(nav)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        self.back = QPushButton("Назад")
        self.forward = QPushButton("Далее")
        self.forward.setObjectName("primary")
        self.back.clicked.connect(self.previous)
        self.forward.clicked.connect(self.advance)
        nav_layout.addWidget(self.back)
        nav_layout.addWidget(self.forward, 1)
        self.change = QPushButton("Подключить другой телефон")
        self.change.clicked.connect(self.reset)
        self.guide_widgets = [self.step_count, self.progress, self.step_title,
                              self.step_detail, self.step_hint, self.state_box,
                              self.recheck, self.confirm, nav, self.change]
        for widget in self.guide_widgets:
            content.addWidget(widget)
        self.services = ServicePanel(self.submit_action, self.switch_for_migration, self.stop_screen)
        self.services.billing_enabled=self.billing_enabled
        content.addWidget(self.services)
        seller=getattr(self.billing,"seller",None)
        if seller:
            content.addWidget(label("Продавец: "+seller["employee"]+" · "+seller["store"],"muted"))
            self.seller_exit=QPushButton("Выйти / сменить продавца")
            self.seller_exit.clicked.connect(self.close)
            content.addWidget(self.seller_exit)
        self.end_session = QPushButton("Завершить работу с телефоном")
        self.end_session.clicked.connect(self.reset)
        content.addWidget(self.end_session)
        layout.addWidget(label("Данные и пароли не отправляются на сервер. Код разблокировки вводит только владелец.", "muted"))
        layout.addStretch()
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.tick)
        self.poll_delay = 0
        self.reset()
        if auto_poll:
            self.timer.start()

    def reset(self):
        if self.action_pending is not None:
            return
        if not self.stop_screen():
            return
        self.generation += 1
        self.migration_pending = None
        self.brand = None
        self.accepted = None
        self.status = Status("waiting", "", "")
        self.index = 0
        self.confirm.setChecked(False)
        self.heading.setText("Подключим телефон")
        self.intro.setText("Не нужен опыт. Покажем, куда нажать на телефоне, и сами проверим подключение.")
        self.selector.setCurrentIndex(0)
        for widget in (self.choose_text, self.selector, self.start):
            widget.show()
        for widget in self.guide_widgets:
            widget.hide()
        self.services.reset()
        self.services.hide()
        self.end_session.hide()
        self.cancel_migration.hide()
        self.selector.setFocus()

    def switch_for_migration(self, plan, report, target_platform="android"):
        if not self.accepted or self.action_pending is not None or self.screen_controller.running:
            return
        try:
            if isinstance(plan,ContactPackage):
                if plan.source_id!=self.accepted or plan.target_platform!=target_platform or plan.source_platform!=("ios" if self.brand==APPLE else "android"):
                    raise AndroidError("Wrong source")
                package=plan
            else:
                package = (from_ios_export(self.accepted, plan, report, target_platform) if self.brand == APPLE
                           else from_export(self.accepted, plan, report, target_platform))
        except (AndroidError, ValueError, AttributeError, TypeError):
            self.services.show_error("Копия не полностью проверена. Завершите копирование перед переносом.")
            return
        self.reset()
        self.migration_pending = package
        self.cancel_migration.show()
        self.heading.setText("Теперь подключим iPhone" if target_platform=="ios" else "Теперь подключим новый Android")
        self.intro.setText("Шаг 2 из 2. Отключите старый телефон. Выберите производителя нового телефона и пройдите инструкцию. Копия сохранена на компьютере.")

    def begin(self):
        if self.selector.currentIndex() <= 0:
            return
        self.generation += 1
        self.brand = self.selector.currentText()
        if self.migration_pending and ("ios" if self.brand==APPLE else "android")!=self.migration_pending.target_platform:
            self.brand = None
            self.intro.setText("Выберите iPhone или отмените перенос." if self.migration_pending.target_platform=="ios" else "Для этой операции нужен новый Android. Выберите Android или отмените перенос.")
            return
        self.index = 0
        self.status = Status("checking", "Проверяем подключение", "Следуйте инструкции на экране.")
        for widget in (self.choose_text, self.selector, self.start):
            widget.hide()
        for widget in self.guide_widgets:
            widget.show()
        self.heading.setText("Подключение: " + self.brand)
        self.intro.setText("Выполняйте по одному действию. Можно вернуться назад в любой момент.")
        self.render_step()
        self.request_check()
        self.forward.setFocus()

    def render_step(self):
        if not self.brand:
            return
        guide = steps(self.brand)
        step = guide[self.index]
        self.step_count.setText(f"Шаг {self.index + 1} из {len(guide)}")
        self.progress.setRange(0, len(guide))
        self.progress.setValue(self.index + 1)
        self.step_title.setText(step.title)
        self.step_detail.setText(step.detail)
        self.step_hint.setText(step.hint)
        self.step_hint.setVisible(bool(step.hint))
        self.state_title.setText(self.status.title)
        self.state_detail.setText((self.status.model + "\n" if self.status.model else "") + self.status.detail)
        self.refresh_controls()

    def refresh_controls(self):
        if not self.brand:
            return
        last = self.index == len(steps(self.brand)) - 1
        self.confirm.setVisible(last and self.accepted is None)
        self.back.setEnabled(self.accepted is None)
        self.forward.setText("Готово, телефон подключён" if last else "Далее")
        correct_target = not self.migration_pending or self.status.local_id != self.migration_pending.source_id
        self.forward.setEnabled(self.accepted is None and
                                (not last or (correct_target and can_finish(self.status, last, self.confirm.isChecked()))))
        if last and not correct_target:
            self.state_title.setText("Это старый телефон")
            self.state_detail.setText("Отключите его и подключите другой телефон.")

    def previous(self):
        if self.index == 0:
            self.reset()
        else:
            self.index -= 1
            self.render_step()

    def advance(self):
        if not self.brand or self.accepted:
            return
        if self.index < len(steps(self.brand)) - 1:
            self.index += 1
            self.render_step()
            return
        if not can_finish(self.status, True, self.confirm.isChecked()):
            return
        if self.migration_pending:
            try:
                self.migration_pending.check_target(self.brand, self.status.local_id)
            except AndroidError:
                self.refresh_controls()
                return
        self.accepted = self.status.local_id
        self.heading.setText("Телефон подключён")
        self.intro.setText("Выберите нужную услугу. Мы покажем дальнейшие действия.")
        for widget in self.guide_widgets:
            widget.hide()
        self.services.open_session(self.brand, self.status.model)
        if self.migration_pending:
            package = self.migration_pending
            self.migration_pending = None
            self.cancel_migration.hide()
            if isinstance(package,ContactPackage):
                self.services.open_contact_target(package)
            elif package.target_platform=="ios":
                self.services.open_ios_migration_target(package)
            else:
                self.services.open_migration_target(package)
        self.services.show()
        self.end_session.show()
        self.services.diagnostics.setFocus()

    def apply_status(self, status):
        # A different handset or loss of access invalidates the session.
        if self.accepted and (status.code != "ready" or status.local_id != self.accepted):
            self.reset()
            self.intro.setText("Телефон отключён или изменился. Выберите устройство для нового подключения.")
            return
        if status.local_id != self.status.local_id or status.code != "ready":
            self.confirm.setChecked(False)
        self.status = status
        if self.accepted:
            self.state_title.setText(status.title)
            self.state_detail.setText((status.model + "\n" if status.model else "") + status.detail)
        else:
            self.render_step()

    def request_check(self):
        if not self.brand or self.pending is not None or self.action_pending is not None:
            return
        generation = self.generation
        self.pending = (generation, self.executor.submit(self.checker, self.brand))
        self.recheck.setEnabled(False)
        self.recheck.setText("Проверяем…")

    def submit_action(self, action, args):
        if not self.accepted or not self.brand or self.action_pending is not None or self.screen_controller.running:
            return False
        if action=="ios_test_install" and self.billing_enabled:
            self.services.notice.setText("Ad Hoc — только автономный тест правообладателя, не платная услуга.")
            return False
        session = self.session_factory(self.brand, self.accepted)
        if action in ("distribution_catalog","distribution_download","distribution_observe"):
            if not self.billing_enabled or not self.billing:return False
            def distribution_action():
                session.verify(self.checker)
                c=self.billing.client
                if action=="distribution_catalog":
                    result=distribution_client.sync(c)
                elif action=="distribution_download":
                    row,directory,consent=args
                    seller=getattr(self.billing,"seller",None)
                    scope=(seller["station_id"]+":"+seller["employee_id"]) if seller else c.token
                    result=self.billing.track(action,lambda:distribution_client.resume_download(c,row,directory,scope=scope,owner_confirmed=consent))
                else:
                    row,status,consent=args
                    observation=session.run("distribution_observe_local",(row,status,consent),checker=self.checker)
                    result=distribution_client.report(c,row,observation,owner_confirmed=consent)
                session.verify(self.checker)
                return result
            self.pending=None
            self.action_pending=(action,self.executor.submit(distribution_action))
            self.end_session.setEnabled(False)
            return True
        if action in ("billing_overview","billing_reconcile"):
            if not self.billing:
                self.services.billing_notice.setText("Коммерческий сервер не настроен. Обратитесь к администратору.")
                return False
            fn=self.billing.overview if action=="billing_overview" else self.billing.reconcile
            self.pending=None
            self.action_pending=(action,self.executor.submit(fn))
            self.end_session.setEnabled(False)
            return True
        if self.billing_enabled and action in PAID_ACTIONS:
            if self.billing is None:
                self.services.billing_notice.setText("Коммерческий режим: сервер не настроен. Услуга заблокирована.")
                return False
            try:
                s=scope(action,args,self.brand)
                account=self.services.billing_account
                if account is None:
                    raise BillingError("Сначала обновите тарифы в разделе «Коммерческий учёт».")
                svc=next((v for v in account["services"] if v["id"]==s["service"]),None)
                if svc is None:
                    raise BillingError("Услуга недоступна по тарифу.")
                quote={"plan":account["plan"],"price":svc["price"],"units":svc["units"]}
                charge=(f'{svc["price"]/100:.2f} ₽' if account["plan"]=="wallet" else
                        f'{svc["units"]} ед.' if account["plan"]=="credits" else "0 (в рамках тарифа)")
            except BillingError as exc:
                self.services.billing_notice.setText(str(exc))
                return False
            except (KeyError,TypeError,ValueError):
                self.services.billing_notice.setText("Тариф неизвестен. Обновите данные.")
                return False
            selected=self.accepted
            generation=self.generation
            reply=QMessageBox.question(self,"Подтверждение резерва",
                f'{svc["name"]}: {charge}. Объектов: {s["expected_count"]}. Резерв перед началом; списание только после независимой проверки. Продолжить?',
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
            if reply!=QMessageBox.StandardButton.Yes or self.accepted!=selected or self.generation!=generation or self.action_pending is not None:
                return False
            self.pending=None
            def execute_paid():
                session.verify(self.checker)
                return self.billing.execute(action,args,session.brand,quote,
                    lambda:session.run(action,args,checker=self.checker))
            self.action_pending=(action,self.executor.submit(execute_paid))
            self.end_session.setEnabled(False)
            return True
        # A queued probe is older than the operation's own readiness check.
        self.pending = None
        if action == "screen_start":
            mode, fullscreen, consent, control_consent = args
            if consent is not True or (mode == "control" and control_consent is not True):
                return False
            def start_screen():
                return self.screen_controller.start(session.brand,session.local_id,self.checker,mode=mode,
                    fullscreen=fullscreen,owner_confirmed=True)
            future=self.executor.submit(self.billing.track,action,start_screen) if self.billing and getattr(self.billing,"seller",None) else self.executor.submit(start_screen)
        else:
            if self.billing and getattr(self.billing,"seller",None) and action in ACTIVITIES:
                future=self.executor.submit(self.billing.track,action,lambda:session.run(action,args,checker=self.checker))
            else:
                def run_local():
                    if self.billing and getattr(self.billing,"seller",None):self.billing.require_session()
                    return session.run(action,args,checker=self.checker)
                future = self.executor.submit(run_local)
        self.action_pending = (action, future)
        self.end_session.setEnabled(False)
        return True

    def stop_screen(self):
        try:
            self.screen_controller.stop()
        except Exception:
            self.services.notice.setText("Не удалось закрыть окно. Закройте scrcpy вручную и повторите.")
            return False
        if self.services.screen_running:
            self.services.screen_finished("Экран закрыт. Разрешения сброшены.")
        return True

    def tick(self):
        if self.heartbeat_pending is not None and self.heartbeat_pending.done():
            try:self.heartbeat_pending.result()
            except Exception:pass
            self.heartbeat_pending=None
        if self.billing and getattr(self.billing,"seller",None) and self.heartbeat_pending is None and self.action_pending is None and time.monotonic()>=self.next_heartbeat:
            self.next_heartbeat=time.monotonic()+45
            self.heartbeat_pending=self.executor.submit(self.billing.client.req,"/v2/staff/heartbeat",{})
        if self.action_pending is None:
            exit_code = self.screen_controller.poll()
            if exit_code is not None:
                self.services.screen_finished("Экран закрыт." if exit_code == 0 else
                    "Экран закрыт из-за ошибки. Проверьте кабель, разблокируйте телефон и попробуйте снова.")
        if self.action_pending is not None:
            self.services.poll_batch()
            action, future = self.action_pending
            if not future.done():
                return
            self.action_pending = None
            self.end_session.setEnabled(True)
            try:
                result = future.result()
            except ConnectionLost as exc:
                message = friendly_error(exc, action)
                self.reset()
                self.intro.setText(message)
                return
            except Exception as exc:
                if isinstance(exc,BillingError):
                    self.services.billing_notice.setText(str(exc))
                    self.services.show_error("Коммерческая операция остановлена. Проверьте статус в учёте.")
                elif action.startswith("billing_"):
                    self.services.billing_account=None
                    self.services.show_error("Сервер учёта недоступен. Оплачиваемые операции заблокированы до обновления тарифа.")
                else:
                    self.services.show_error(friendly_error(exc, action))
                if action == "screen_start":
                    self.services.screen_finished(friendly_error(exc, action))
            else:
                if isinstance(result,Billed):
                    self.services.billing_notice.setText(result.notice)
                    result=result.result
                self.services.show_result(action, result)
                if action == "ios_media_copy" and result.disconnected:
                    summary = f"Связь потеряна. Сохранено и проверено: {result.copied} из {len(result.outcomes)}. Копии остались на ПК. Подключите телефон заново."
                    self.reset()
                    self.intro.setText(summary)
                    return
                if action == "apps_install" and result.disconnected:
                    summary = f"Связь потеряна. Подтверждено установок: {result.installed} из {len(result.outcomes)}. Проверьте телефон перед повтором."
                    self.reset()
                    self.intro.setText(summary)
                    return
                if action == "batch_copy" and result.disconnected:
                    report = self.services.report
                    summary = f"Связь с телефоном потеряна. Проверено и сохранено: {report.copied} из {len(report.outcomes)}. Копии остались в выбранной папке. Подключите телефон заново."
                    self.reset()
                    self.intro.setText(summary)
                    return
                if action in ("import_copy", "migration_copy") and result.disconnected:
                    summary = (f"Связь потеряна. Проверено и перенесено: {result.copied} из {len(result.outcomes)}. "
                               "Проверьте новую папку на телефоне перед повтором. Подключите телефон заново.")
                    self.reset()
                    self.intro.setText(summary)
                    return
            self.poll_delay = 0
            self.request_check()
            return
        if self.pending is not None:
            generation, future = self.pending
            if not future.done():
                return
            self.pending = None
            self.recheck.setEnabled(True)
            self.recheck.setText("Проверить снова")
            try:
                status = future.result()
            except Exception:
                status = Status("error", "Не удалось проверить подключение",
                                "Повторите проверку или обратитесь к администратору.")
            if generation == self.generation and self.brand:
                self.apply_status(status)
            self.poll_delay = 8
        elif self.brand:
            if self.poll_delay > 0:
                self.poll_delay -= 1
            else:
                self.request_check()

    def closeEvent(self, event):
        if self.action_pending is not None:
            self.services.notice.setText("Операция ещё выполняется. Дождитесь результата перед закрытием программы.")
            event.ignore()
            return
        if not self.stop_screen():
            event.ignore()
            return
        self.timer.stop()
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    window = ConnectionWizard()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
