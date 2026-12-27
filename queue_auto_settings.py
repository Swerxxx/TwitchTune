"""Experimental shared queue option, alongside the 1.1.27 manual option."""
from PySide6.QtCore import QTimer,Qt
from PySide6.QtWidgets import QGroupBox,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QMessageBox
from queue_auto_config import service_origin
from queue_auto import Api, SharedPublisher, read_mode, write_mode, ID


class AutoQueueSettings(QGroupBox):
    def __init__(self,owner,profile):
        super().__init__('Общая очередь Twitch · закрытый пилот')
        self.owner,self.profile=owner,profile
        self.origin=service_origin()
        self.mode=read_mode(profile)
        self.channel=''
        self.user=''
        self.worker=None
        self.pending_restart=False
        layout=QVBoxLayout(self)
        hint=QLabel('Общий сервис пока доступен только допущенным каналам. После входа в Twitch опубликуй очередь только своего канала. '
                    'Первое подключение требует отдельного подтверждения личности Twitch без передачи ключей наград. Прежняя ручная очередь на другом Worker продолжит работать, пока ты сам её не отключишь.')
        hint.setWordWrap(True);layout.addWidget(hint)
        self.status=QLabel('Сначала войди в Twitch.')
        self.status.setTextFormat(Qt.PlainText);self.status.setWordWrap(True);layout.addWidget(self.status)
        line=QHBoxLayout()
        self.enable=QPushButton('Подключить')
        self.disable=QPushButton('Отключить и отозвать')
        self.enable.clicked.connect(self.connect_clicked);self.disable.clicked.connect(self.disconnect_clicked)
        line.addWidget(self.enable);line.addWidget(self.disable);line.addStretch(1);layout.addLayout(line)
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(500)
        self.refresh()

    def refresh(self):
        running=bool(self.worker and self.worker.thread.is_alive())
        if self.pending_restart and not running and self.origin and self.channel and self.mode['enabled'] and self.mode['channel_id']==self.channel:
            self.pending_restart=False;self.start(False);running=True
        self.enable.setEnabled(bool(self.origin and self.channel and not running))
        self.disable.setEnabled(bool(self.mode['channel_id']))
        if not self.origin:
            self.status.setText('Общий сервис ещё не настроен. Обычная версия подключения работает как раньше.')
        elif self.mode['enabled'] and not self.channel:self.status.setText('Сначала войди в Twitch.')
        elif self.mode['enabled'] and self.mode['channel_id']!=self.channel:
            self.status.setText('Вход изменился. Общая очередь не публикуется для другого аккаунта.')
        elif self.worker:self.status.setText(self.worker.status)
        elif not self.channel:self.status.setText('Сначала войди в Twitch.')
        else:self.status.setText('Отключено · подключи очередь канала '+self.user)

    def before_login(self):
        # Never publish a queue under another account just because the user switches Twitch login.
        self.pending_restart=False
        self.channel=self.user=''
        if self.worker:self.worker.close()

    def after_login(self,info):
        self.channel=str(info.get('user_id') or '')
        self.user=str(info.get('login') or '')
        if not ID.fullmatch(self.channel):self.channel=''
        if self.origin and self.channel and self.mode['enabled'] and self.mode['channel_id']==self.channel:
            # A normally closed application silently renews its own scoped refresh credential.
            if not self.worker or not self.worker.thread.is_alive():
                self.start(False)
            else:self.pending_restart=True
        self.refresh()

    def start(self,interactive):
        if self.worker and self.worker.thread.is_alive():return
        self.worker=SharedPublisher(self.owner.store,Api(self.origin,self.channel),interactive=interactive).start()
        self.owner.auto_queue=self.worker

    def connect_clicked(self):
        if not self.channel or not self.origin:return
        if self.mode['enabled'] and self.mode['channel_id']!=self.channel:
            QMessageBox.information(self,'Предыдущий канал','Сначала отключи и отзови ключ предыдущего канала.')
            return
        if QMessageBox.question(self,'Публикация очереди канала',
             'Убедись, что текущая очередь принадлежит аккаунту '+self.user+'. Названия и позиции будут доступны зрителям. '
             'Прежняя ручная синхронизация не изменится, пока ты не отключишь её отдельно. Продолжить?')!=QMessageBox.Yes:return
        try:
            write_mode(self.profile,True,self.channel)
            self.mode=read_mode(self.profile)
            self.start(True)
        except (ValueError,OSError):
            self.status.setText('Не удалось сохранить настройку. Публикация не запущена.')
        self.refresh()

    def disconnect_clicked(self):
        channel=self.mode['channel_id']
        self.pending_restart=False
        if not channel:return
        try:write_mode(self.profile,False,channel);self.mode=read_mode(self.profile)
        except (ValueError,OSError):return
        if not self.origin:
            self.refresh();return
        if self.worker and self.worker.thread.is_alive():self.worker.close(revoke=True)
        else:
            api=Api(self.origin,channel)
            worker=SharedPublisher(self.owner.store,api)
            worker.close(revoke=True);self.worker=worker.start()
        self.refresh()

    def stop(self):
        if self.worker:self.worker.close()
