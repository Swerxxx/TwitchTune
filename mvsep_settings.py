"""Opt-in cloud separation settings."""
import keyring
from keyring.errors import PasswordDeleteError
from PySide6.QtWidgets import QCheckBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

SERVICE = 'TwitchTune.MVSEP'
ACCOUNT = 'api-token'


def get_key():
    try:
        return keyring.get_password(SERVICE, ACCOUNT) or ''
    except Exception:
        return ''


def save_key(value):
    try:
        if value:
            keyring.set_password(SERVICE, ACCOUNT, value)
        else:
            try:
                keyring.delete_password(SERVICE, ACCOUNT)
            except PasswordDeleteError:
                pass
    except Exception:
        raise ValueError('Системное хранилище ключей недоступно.') from None


class MVSEPSettings(QGroupBox):
    def __init__(self, owner):
        super().__init__('Облачный инструментал · MVSEP')
        self.owner = owner
        layout = QVBoxLayout(self)
        hint = QLabel('По умолчанию используется обработка на этом компьютере. Включи MVSEP, чтобы кнопка «Бит» загружала текущий аудиофайл в облачный сервис. Нужен бесплатный API-ключ MVSEP; платные кредиты не используются.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.enabled = QCheckBox('Обрабатывать через MVSEP (облачная загрузка аудио)')
        self.enabled.setChecked(bool(owner.cfg.get('mvsep_enabled')))
        self.enabled.toggled.connect(self.set_enabled)
        layout.addWidget(self.enabled)
        row = QWidget(); line = QHBoxLayout(row); line.setContentsMargins(0, 0, 0, 0)
        self.field = QLineEdit(); self.field.setEchoMode(QLineEdit.Password); self.field.setMaxLength(512)
        self.field.setPlaceholderText('Ключ сохранён' if get_key() else 'Вставь API-ключ MVSEP')
        line.addWidget(self.field, 1)
        save = QPushButton('Сохранить'); save.clicked.connect(self.save)
        delete = QPushButton('Удалить'); delete.clicked.connect(self.delete)
        line.addWidget(save); line.addWidget(delete)
        form = QFormLayout(); form.addRow('API-ключ', row); layout.addLayout(form)
        self.info = QLabel('Файлы до 100 МБ и 10 минут. Проверка доступна только для аккаунтов без платных минут.')
        self.info.setWordWrap(True); layout.addWidget(self.info)

    def set_enabled(self, value):
        self.owner.cfg['mvsep_enabled'] = bool(value)
        self.owner.save_mvsep_enabled()

    def save(self):
        value = self.field.text().strip()
        if not value:
            self.info.setText('Вставь API-ключ MVSEP.')
            return
        try:
            save_key(value)
        except ValueError as exc:
            self.info.setText(str(exc)); return
        self.field.clear(); self.field.setPlaceholderText('Ключ сохранён')
        self.info.setText('Ключ MVSEP сохранён в системном хранилище.')

    def delete(self):
        try:
            save_key('')
        except ValueError as exc:
            self.info.setText(str(exc)); return
        self.field.clear(); self.field.setPlaceholderText('Вставь API-ключ MVSEP')
        self.info.setText('Ключ MVSEP удалён.')
