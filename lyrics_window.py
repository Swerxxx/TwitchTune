"""Nonmodal lyrics reader; background work is owned by Main, not the popup."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QTextCursor, QTextBlockFormat
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
                              QPushButton, QComboBox, QTextEdit, QFrame, QWidget)
from lyrics import song_query, plain_text, exact_match
from lyrics_web_pages import lyric_page
from soundcloud_text import soundcloud_profile_handle


def load_soundcloud_artist(owner, row, cancelled, done):
    from media import recover_soundcloud_artist

    owner.run_async(lambda: recover_soundcloud_artist(owner.store, row, cancelled),
                    done, lambda _: None)


class LyricsDialog(QDialog):
    def __init__(self, row, client, parent, results=None):
        super().__init__(parent)
        self.row, self.client, self.owner = row, client, parent
        self.closed, self.generation = False, 0
        self.setWindowTitle('Текст песни · ' + row['title'])
        screen = self.screen().availableGeometry()
        self.resize(min(720, max(430, screen.width() - 60)), min(820, max(440, screen.height() - 80)))
        self.setMinimumSize(430, 440)
        self.setWindowModality(Qt.NonModal)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 24, 26, 20)
        layout.setSpacing(14)
        title = QLabel('ACID DECK  /  ТЕКСТ ПЕСНИ')
        title.setObjectName('section')
        layout.addWidget(title)
        artist, track = song_query(row)
        self.source_artist = artist
        self.soundcloud = row.get('source') == 'SoundCloud'
        self.profile_hint = soundcloud_profile_handle(row.get('url')) if self.soundcloud else ''
        self.track_label = QLabel(track or row['title'])
        self.track_label.setTextFormat(Qt.PlainText)
        self.track_label.setObjectName('lyricsTitle')
        self.track_label.setWordWrap(True)
        layout.addWidget(self.track_label)
        self.artist_label = QLabel()
        self.artist_label.setTextFormat(Qt.PlainText)
        self.artist_label.setObjectName('muted')
        self.artist_label.setWordWrap(True)
        self.show_artist()
        layout.addWidget(self.artist_label)
        toolbar = QHBoxLayout()
        self.refine = QPushButton('Уточнить поиск')
        self.refine.setCheckable(True)
        toolbar.addWidget(self.refine)
        self.description_button=QPushButton('Описание SoundCloud')
        self.description_button.setVisible(self.soundcloud)
        self.description_button.clicked.connect(lambda: self.owner.show_soundcloud_description(self.row))
        toolbar.addWidget(self.description_button)
        toolbar.addStretch()
        self.font_size = 15
        for caption, step in [('А−', -1), ('А+', 1)]:
            button = QPushButton(caption)
            button.setFixedWidth(46)
            button.clicked.connect(lambda checked=False, delta=step: self.resize_text(delta))
            toolbar.addWidget(button)
        layout.addLayout(toolbar)
        self.search_panel = QWidget()
        panel_layout = QVBoxLayout(self.search_panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        inputs = QHBoxLayout()
        self.artist = QLineEdit(artist)
        self.artist.setPlaceholderText('Исполнитель')
        self.track = QLineEdit(track)
        self.track.setPlaceholderText('Название или ссылка на трек')
        inputs.addWidget(self.artist)
        inputs.addWidget(self.track, 1)
        self.search_button = QPushButton('Найти')
        self.search_button.clicked.connect(self.search)
        self.artist.returnPressed.connect(self.search)
        self.track.returnPressed.connect(self.search)
        inputs.addWidget(self.search_button)
        panel_layout.addLayout(inputs)
        cloud_controls = QHBoxLayout()
        self.cloud_search = QPushButton('Поиск по API')
        self.cloud_search.clicked.connect(lambda: self.search(cloud_only=True))
        cloud_controls.addWidget(self.cloud_search)
        keys = QPushButton('Настроить API')
        keys.clicked.connect(self.show_cloud_settings)
        cloud_controls.addWidget(keys)
        cloud_controls.addStretch()
        panel_layout.addLayout(cloud_controls)
        layout.addWidget(self.search_panel)
        self.refine.toggled.connect(self.search_panel.setVisible)
        self.search_panel.hide()
        self.info = QLabel('')
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        self.info.setObjectName('muted')
        layout.addWidget(self.info)
        self.versions = QComboBox()
        self.versions.setPlaceholderText('Выбери подходящую запись')
        self.versions.currentIndexChanged.connect(self.show_version)
        layout.addWidget(self.versions)
        reader = QFrame()
        reader.setObjectName('lyricsPaper')
        reader_layout = QVBoxLayout(reader)
        reader_layout.setContentsMargins(14, 14, 14, 14)
        self.body = QTextEdit()
        self.body.setObjectName('lyricsBody')
        self.body.setReadOnly(True)
        self.body.setAcceptRichText(False)
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.resize_text(0)
        self.body.setPlaceholderText('Здесь появится найденный текст.')
        reader_layout.addWidget(self.body)
        layout.addWidget(reader, 1)
        footer = QLabel('Источники: LRCLIB · Lyrics.ovh · Genius · Яндекс Музыка')
        self.source_label = footer
        footer.setObjectName('micro')
        footer.setWordWrap(True)
        footer_line = QHBoxLayout()
        footer_line.addWidget(footer, 1)
        self.open_source = QPushButton('Открыть источник')
        self.open_source.clicked.connect(self.open_lyric_page)
        self.open_source.hide()
        footer_line.addWidget(self.open_source)
        layout.addLayout(footer_line)
        self.finished.connect(self.finish_reader)
        if results is None:
            self.search()
        else:
            self.show_results(results)
        if self.soundcloud and not artist:
            load_soundcloud_artist(self.owner, row, lambda: self.closed or self.owner.closing,
                                   self.artist_recovered)

    def show_artist(self, result_artist=''):
        selected = str(result_artist or '').strip()
        if self.soundcloud and self.source_artist:
            selected = self.source_artist
        self.artist_label.setText(selected or self.source_artist or self.profile_hint or 'Неизвестный исполнитель')

    def artist_recovered(self, artist):
        if self.closed or self.owner.closing or not artist:
            return
        self.source_artist = artist
        self.row = dict(self.row, artist=artist)
        if not self.artist.isModified() and not self.artist.text().strip():
            self.artist.setText(artist)
        self.show_artist()

    def resize_text(self, delta):
        self.font_size = max(11, min(24, self.font_size + delta))
        self.body.setStyleSheet(f'QTextEdit#lyricsBody {{ font: {self.font_size}pt "Segoe UI"; }}')

    def set_lyrics(self, text):
        self.body.setPlainText(text)
        cursor = self.body.textCursor()
        cursor.select(QTextCursor.Document)
        spacing = QTextBlockFormat()
        spacing.setLineHeight(150.0, QTextBlockFormat.ProportionalHeight.value)
        cursor.mergeBlockFormat(spacing)
        cursor.clearSelection()
        cursor.movePosition(QTextCursor.Start)
        self.body.setTextCursor(cursor)

    def finish_reader(self, *_):
        self.closed = True
        self.deleteLater()

    def show_cloud_settings(self):
        self.owner.open_lyrics_cloud_settings()
        self.reject()

    def open_lyric_page(self):
        record = self.versions.currentData() or {}
        if destination := lyric_page(record.get('sourceUrl')):
            QDesktopServices.openUrl(QUrl(destination[1]))

    def search(self, *, cloud_only=False):
        if self.closed:
            return
        self.generation += 1
        generation = self.generation
        artist, track = self.artist.text().strip(), self.track.text().strip()
        self.info.setText('Поиск через API…' if cloud_only else 'Поиск текста…')
        self.search_button.setEnabled(False)
        self.cloud_search.setEnabled(False)
        self.owner.run_async(
            lambda: self.client.search(artist, track, self.row.get('duration', 0), force=True, row=self.row,
                cloud_only=cloud_only,
                cancelled=lambda: self.closed or self.owner.closing or generation != self.generation),
            lambda rows: self.show_results(rows) if not self.closed and generation == self.generation else None,
            lambda error: self.show_error(error) if not self.closed and generation == self.generation else None)

    def show_error(self, error):
        if self.closed:
            return
        self.search_button.setEnabled(True)
        self.cloud_search.setEnabled(True)
        self.info.setText(str(error)+(' На экране оставлен предыдущий результат.' if self.body.toPlainText() else ''))

    def show_results(self, results):
        if self.closed:
            return
        self.search_button.setEnabled(True)
        self.cloud_search.setEnabled(True)
        if not results and self.body.toPlainText():
            self.info.setText('Новых совпадений нет. Показан предыдущий текст.')
            return
        self.open_source.hide()
        self.versions.blockSignals(True)
        self.versions.clear()
        for row in results:
            secs = int(row.get('duration') or 0)
            artist = str(row.get('artistName') or '').strip()
            if self.soundcloud:
                artist = artist or self.source_artist or self.profile_hint
            label = f"{artist} — {row['trackName']}" if artist else row['trackName']
            if row.get('albumName'):
                label += ' · ' + row['albumName']
            label += ' · ' + row.get('source', 'LRCLIB')
            if secs:
                label += f' · {secs//60}:{secs%60:02}'
            self.versions.addItem(label, row)
        self.versions.setCurrentIndex(-1)
        self.versions.blockSignals(False)
        self.body.clear()
        self.versions.setVisible(len(results) > 1)
        if not results:
            self.refine.setChecked(True)
            self.info.setText('Текст не найден. Уточни исполнителя и название и нажми «Найти».')
            return
        artist, title = self.artist.text().strip(), self.track.text().strip()
        first = results[0]
        if not first.get('needsSelection') and (first.get('source') in ('SoundCloud', 'Яндекс Музыка')
                or exact_match(first, artist, title, self.row.get('duration', 0))):
            self.versions.setCurrentIndex(0)
        else:
            self.versions.show()
            self.refine.setChecked(True)
            self.info.setText('Найдены возможные совпадения. Выбери нужную запись из списка.')

    def show_version(self, index):
        if self.closed or index < 0:
            return
        record = self.versions.itemData(index)
        source = ('SoundCloud · полное описание' if record.get('descriptionFallback') else 'SoundCloud · описание трека') if record.get('source') == 'SoundCloud' else record.get('source', 'LRCLIB')
        label = 'Источник текста: ' + source
        if record.get('searchProvider'):
            label += ' · ' + record['searchProvider']
        if record.get('cachedCopy'):
            label += ' · сохранённый текст'
        self.source_label.setText(label)
        self.source_label.setToolTip(record.get('sourceUrl', ''))
        self.open_source.setVisible(bool(lyric_page(record.get('sourceUrl'))))
        text = plain_text(record)
        if text:
            self.track_label.setText(record['trackName'])
            self.show_artist(record.get('artistName'))
            self.info.setText('Показано полное описание: оно может содержать ссылки, контакты и сведения о релизе.' if record.get('descriptionFallback') else ('Показан ранее сохранённый текст. Для новой проверки нажми «Найти».' if record.get('cachedCopy') else ''))
            # Never interpret provider data as HTML or executable rich text.
            self.set_lyrics(text)
        elif record.get('linkOnly'):
            self.track_label.setText(record['trackName'])
            self.show_artist(record.get('artistName'))
            self.info.setText('Нашлась страница песни. Нажми «Открыть источник», чтобы прочитать её в браузере.')
            self.body.clear()
        elif record.get('instrumental'):
            self.info.setText('Эта запись отмечена как инструментальная — текста нет.')
            self.body.clear()
        else:
            self.info.setText('Для этой версии текст не найден.')
            self.body.clear()

class SoundCloudDescriptionDialog(QDialog):
    def __init__(self, row, parent):
        super().__init__(parent)
        self.row, self.owner = row, parent
        self.closed = False
        self.setWindowTitle('Описание SoundCloud · ' + row['title'])
        self.resize(620, 580)
        layout = QVBoxLayout(self)
        title = QLabel(row['title'])
        title.setTextFormat(Qt.PlainText)
        title.setWordWrap(True)
        title.setObjectName('lyricsTitle')
        layout.addWidget(title)
        self.artist_label = QLabel()
        self.artist_label.setTextFormat(Qt.PlainText)
        self.artist_label.setObjectName('muted')
        self.artist_label.setWordWrap(True)
        layout.addWidget(self.artist_label)
        self.info = QLabel('Описание SoundCloud')
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.body = QTextEdit()
        self.body.setObjectName('lyricsBody')
        self.body.setReadOnly(True)
        self.body.setAcceptRichText(False)
        layout.addWidget(self.body, 1)
        self.refresh_button = QPushButton('Обновить описание')
        self.refresh_button.clicked.connect(self.load_description)
        layout.addWidget(self.refresh_button)
        self.finished.connect(self.finish_reader)
        current = parent.store.get(row['id']) or row
        artist, _ = song_query(current)
        self.show_artist(artist)
        if current.get('soundcloud_description'):
            self.body.setPlainText(current['soundcloud_description'])
            if not artist:
                load_soundcloud_artist(self.owner, current, self.cancelled, self.show_artist)
        else:
            self.load_description()

    def cancelled(self):
        return self.closed or self.owner.closing

    def show_artist(self, artist):
        if not self.cancelled():
            self.artist_label.setText(artist or soundcloud_profile_handle(self.row.get('url'))
                                      or 'Неизвестный исполнитель')

    def finish_reader(self):
        self.closed = True
        self.deleteLater()

    def load_description(self):
        from media import soundcloud_lyrics

        row = self.owner.store.get(self.row['id']) or self.row
        self.refresh_button.setEnabled(False)
        self.info.setText('Получаем описание SoundCloud…')

        def done(record):
            if self.cancelled():
                return
            current = self.owner.store.get(row['id']) or row
            self.show_artist(song_query(current)[0])
            self.refresh_button.setEnabled(True)
            if record:
                self.body.setPlainText(record['plainLyrics'])
                self.info.setText('Описание SoundCloud')
            else:
                self.info.setText('Описание пустое или SoundCloud не ответил. Попробуй ещё раз.')

        self.owner.run_async(
            lambda: soundcloud_lyrics(self.owner.store, row, cancelled=self.cancelled, force=True, full=True),
            done, lambda _: done(None),
        )
