"""Play new-order sounds separately from the music player."""

import re
import shutil
import uuid
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QGroupBox, QHBoxLayout,
                               QLabel, QPushButton, QVBoxLayout)

from core import save_config


# Default clip selected by the user: https://www.myinstants.com/ru/instant/taksi-90986/
DEFAULT_SOUND = Path(__file__).resolve().with_name('assets') / 'order-notification.mp3'
FORMATS = ('.wav', '.mp3', '.ogg', '.m4a')


class OrderNotifications(QGroupBox):
    def __init__(self, owner, profile):
        super().__init__('ЗВУК НОВОГО ЗАКАЗА', owner)
        self.owner, self.profile = owner, Path(profile)
        self.sound_folder = self.profile / 'notification-sounds'
        self.pending = 0
        self.playing = False
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.45)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.mediaStatusChanged.connect(self.media_status_changed)
        self.player.errorOccurred.connect(self.playback_failed)

        layout = QVBoxLayout(self)
        self.enabled = QCheckBox('Воспроизводить звук при новом заказе')
        self.enabled.setChecked(bool(owner.cfg.get('order_sound_enabled', True)))
        self.enabled.toggled.connect(self.set_enabled)
        layout.addWidget(self.enabled)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName('muted')
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        choose = QPushButton('Выбрать звук…')
        choose.clicked.connect(self.choose_sound)
        actions.addWidget(choose)
        preview = QPushButton('Прослушать')
        preview.clicked.connect(self.enqueue)
        actions.addWidget(preview)
        self.reset = QPushButton('Стандартный звук')
        self.reset.clicked.connect(self.reset_sound)
        actions.addWidget(self.reset)
        actions.addStretch()
        layout.addLayout(actions)
        self.update_label()

    def custom_sound(self):
        name = self.owner.cfg.get('order_sound_file', '')
        if isinstance(name, str) and re.fullmatch(r'[a-f0-9]{32}\.(wav|mp3|ogg|m4a)', name):
            return self.sound_folder / name
        return None

    def update_label(self):
        path = self.custom_sound()
        self.reset.setEnabled(path is not None)
        if path and path.is_file():
            self.status.setText(str(self.owner.cfg.get('order_sound_name') or path.name))
        elif path:
            self.status.setText('Свой файл недоступен. Используется стандартный звук.')
        else:
            self.status.setText('Выбран звук «Такси».')

    def save_settings(self, **settings):
        try:
            save_config(self.profile, self.owner.cfg | settings)
        except OSError:
            self.status.setText('Не удалось сохранить настройки звука.')
            return False
        self.owner.cfg.update(settings)
        return True

    def set_enabled(self, enabled):
        if not self.save_settings(order_sound_enabled=enabled):
            with QSignalBlocker(self.enabled):
                self.enabled.setChecked(not enabled)
        elif not enabled:
            self.stop()

    def choose_sound(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, 'Звук нового заказа', '', 'Аудиофайлы (*.wav *.mp3 *.ogg *.m4a)',
        )
        if not filename:
            return
        source = Path(filename)
        suffix = source.suffix.lower()
        if suffix not in FORMATS:
            self.status.setText('Выбери аудиофайл WAV, MP3, OGG или M4A.')
            return
        path = self.sound_folder / (uuid.uuid4().hex + suffix)
        try:
            self.sound_folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, path)
        except OSError:
            self.status.setText('Не удалось скопировать звуковой файл.')
            self.remove_copy(path)
            return
        if not self.use_sound(path.name, source.name):
            self.remove_copy(path)

    def reset_sound(self):
        self.use_sound('', '')

    def use_sound(self, name, label):
        previous = self.custom_sound()
        if not self.save_settings(order_sound_file=name, order_sound_name=label):
            return False
        self.stop()
        self.player.setSource(QUrl())
        self.remove_copy(previous)
        self.update_label()
        return True

    def remove_copy(self, path):
        if path:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    def notify(self):
        if self.enabled.isChecked():
            self.enqueue()

    def enqueue(self):
        self.pending += 1
        self.play_next()

    def play_next(self):
        if self.playing or not self.pending:
            return
        self.pending -= 1
        self.playing = True
        path = self.custom_sound()
        url = QUrl.fromLocalFile(str(path if path and path.is_file() else DEFAULT_SOUND))
        if url != self.player.source():
            self.player.setSource(url)
        else:
            self.player.setPosition(0)
        self.player.play()

    def media_status_changed(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.playing = False
            QTimer.singleShot(0, self.play_next)

    def playback_failed(self, *_):
        self.pending = 0
        self.playing = False
        self.status.setText('Не удалось воспроизвести звук уведомления.')

    def stop(self):
        self.pending = 0
        self.playing = False
        self.player.stop()
