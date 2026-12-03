"""API key controls for the desktop lyrics search."""
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from lyrics import LyricsError
from lyrics_cloud import SERVICES, get_key, save_key


class LyricsCloudSettings(QGroupBox):
    def __init__(self, owner):
        super().__init__('Поиск текстов через API')
        self.owner = owner
        layout = QVBoxLayout(self)
        hint = QLabel('Можно подключить любой из сервисов. Serper и Tavily находят страницы, '
                      'Gemini уточняет запрос. Облачный поиск получает исполнителя и название песни.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        layout.addLayout(form)
        for provider, (name, url, _, _) in SERVICES.items():
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            field = QLineEdit()
            field.setEchoMode(QLineEdit.Password)
            field.setMaxLength(256)
            field.setAccessibleName('API-ключ ' + name)
            field.setPlaceholderText('Ключ сохранён' if get_key(provider) else 'Вставь API-ключ')
            line.addWidget(field, 1)
            for label, action in (
                ('Сохранить', lambda _, p=provider, f=field: self.update_key(p, f)),
                ('Удалить', lambda _, p=provider, f=field: self.update_key(p, f, remove=True)),
                ('Получить ключ', lambda _, target=url: QDesktopServices.openUrl(QUrl(target))),
            ):
                button = QPushButton(label)
                button.clicked.connect(action)
                line.addWidget(button)
            form.addRow(name, row)
        self.info = QLabel('Ключи хранятся в системном хранилище. Сервисы могут ограничивать число запросов.')
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

    def update_key(self, provider, field, *, remove=False):
        name = SERVICES[provider][0]
        if not remove and not field.text().strip():
            self.info.setText(f'Вставь API-ключ {name}.')
            return
        try:
            save_key(provider, '' if remove else field.text())
        except LyricsError as exc:
            self.info.setText(str(exc))
            return
        field.clear()
        field.setPlaceholderText('Вставь API-ключ' if remove else 'Ключ сохранён')
        self.owner.lyrics_resolver.cloud.reset(provider)
        self.info.setText(f'Ключ {name} удалён.' if remove else f'Ключ {name} сохранён.')
