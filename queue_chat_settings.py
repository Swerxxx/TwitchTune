"""Existing Stream settings UI for the opt-in public queue publisher."""
import os
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout
from queue_chat import read_settings, save_settings, clear_settings


class QueueChatSettings(QGroupBox):
    def __init__(self, owner, profile, *, credentials=None):
        super().__init__('Очередь в чате Twitch · Fossabot / Moobot')
        self.owner, self.profile, self.credentials = owner, profile, credentials
        self.restart_required = False
        layout = QVBoxLayout(self)
        hint = QLabel('После включения бот сможет по команде показать названия и позиции заказов. '
                      'На Worker отправляется только текущая очередь, без аудио, ссылок, сумм донатов и ключей Twitch.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.enabled = QCheckBox('Публиковать очередь для Twitch-бота')
        layout.addWidget(self.enabled)
        form = QFormLayout()
        self.endpoint = QLineEdit()
        self.endpoint.setPlaceholderText('https://имя-worker.workers.dev')
        self.endpoint.setMaxLength(512)
        self.endpoint.setAccessibleName('Адрес Worker очереди')
        form.addRow('HTTPS-адрес', self.endpoint)
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.Password)
        self.token.setMaxLength(128)
        self.token.setAccessibleName('Ключ записи очереди')
        self.token.setPlaceholderText('PUBLISH_TOKEN · пусто: оставить сохранённый')
        form.addRow('Ключ записи', self.token)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        self.apply_button = QPushButton('Сохранить')
        self.disable_button = QPushButton('Отключить и удалить ключ')
        self.apply_button.clicked.connect(self.apply)
        self.disable_button.clicked.connect(self.clear)
        buttons.addWidget(self.apply_button)
        buttons.addWidget(self.disable_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.notice = QLabel('Ключ хранится в системном хранилище учётных данных. После сохранения полностью выйди из TwitchTune и открой снова.')
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.data = {'endpoint': '', 'enabled': False}
        try:
            self.data = read_settings(profile)
        except (ValueError, OSError, TypeError):
            self.notice.setText('Не удалось прочитать настройки. Заполни их заново или отключи синхронизацию.')
        self.enabled.setChecked(self.data['enabled'])
        self.endpoint.setText(self.data['endpoint'])
        self.environment_override = any(os.getenv(k) for k in ('TWITCHTUNE_QUEUE_URL', 'TWITCHTUNE_QUEUE_WRITE_TOKEN'))
        if self.environment_override:
            for field in (self.enabled, self.endpoint, self.token, self.apply_button, self.disable_button):
                field.setEnabled(False)
            self.notice.setText('Используется настройка из переменных окружения. Убери их и перезапусти приложение для настройки здесь.')
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_status)
        self.timer.start(1000)
        self.update_status()

    def update_status(self):
        if self.restart_required:
            self.status.setText('Настройки сохранены · нужен полный перезапуск')
        elif self.owner.chat_queue:
            self.status.setText(self.owner.chat_queue.status)
        elif self.environment_override or self.data['enabled']:
            self.status.setText('Не подключено · проверь адрес и ключ')
        else:
            self.status.setText('Отключено')

    def stop_publisher(self):
        if self.owner.chat_queue:
            self.owner.chat_queue.close()
            self.owner.chat_queue = None

    def apply(self):
        try:
            data = save_settings(self.profile, self.endpoint.text(), self.enabled.isChecked(),
                                 self.token.text(), credentials=self.credentials)
        except (ValueError, OSError) as exc:
            self.notice.setText(str(exc) if isinstance(exc, ValueError) else 'Не удалось сохранить локальные настройки.')
            self.token.clear()
            return
        self.stop_publisher()
        self.data = data
        self.token.clear()
        self.restart_required = self.data['enabled']
        self.update_status()
        self.notice.setText('Сохранено. Полностью выйди из TwitchTune и запусти снова.' if self.restart_required
                            else 'Синхронизация остановлена. Последний снимок перестанет отображаться в течение пяти минут.')

    def clear(self):
        try:
            ok = clear_settings(self.profile, credentials=self.credentials)
        except OSError:
            self.notice.setText('Не удалось отключить синхронизацию в локальных настройках.')
            return
        self.stop_publisher()
        self.data = {'endpoint': '', 'enabled': False}
        self.enabled.setChecked(False)
        self.endpoint.clear()
        self.token.clear()
        self.restart_required = False
        self.update_status()
        self.notice.setText('Синхронизация отключена. Последний снимок перестанет отображаться в течение пяти минут.'
                            if ok else 'Синхронизация отключена, но системное хранилище не удалило ключ. Удали его вручную.')
