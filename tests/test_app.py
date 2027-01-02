"""Offline GUI regression checks; no Twitch account or downloads required."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from threading import Event
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QPoint, QThread, QUrl, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton
from PySide6.QtMultimedia import QMediaPlayer
import app as module


class FakeDownloader:
    def __init__(self, *args, **kwargs):
        self.stop = Event()
        self.submitted = []
    def submit(self, ident):
        self.submitted.append(ident)


class FakePlayer:
    def __init__(self):
        self.state = QMediaPlayer.StoppedState
        self.source = QUrl()
        self.playhead = 0
    def play(self): self.state = QMediaPlayer.PlayingState
    def pause(self): self.state = QMediaPlayer.PausedState
    def stop(self): self.state = QMediaPlayer.StoppedState
    def setSource(self, source): self.source = source
    def playbackState(self): return self.state
    def position(self): return self.playhead
    def duration(self): return 12000
    def setPosition(self, value): self.playhead = value


class FakeClient:
    def __init__(self, client_id, emit):
        self.client_id, self.emit = client_id, emit
        self.tokens, self.user, self.last_validate = {}, {}, 0
        self.closed = False
        self.connected = None
    def close(self): self.closed = True
    def connect(self, reward_id): self.connected = reward_id


class FakeLyrics:
    def search(self, *args, **kwargs):
        return []


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        notification_player = Mock(MediaStatus=QMediaPlayer.MediaStatus)
        notification_player.return_value.source.return_value = QUrl()
        self.patches = [patch.object(module, 'APP', Path(self.folder.name)),
                        patch.object(module, 'Downloader', FakeDownloader),
                        patch.object(module, 'TwitchClient', FakeClient),
                        patch('order_notifications.QAudioOutput'),
                        patch('order_notifications.QMediaPlayer', notification_player),
                        patch.object(module, 'load_saved_cover', return_value=''),
                        patch.object(module, 'load_album_cover', return_value=''),
                        patch.object(module, 'LyricsClient', FakeLyrics),
                        patch('lyrics_sources.GeniusProvider.search', return_value=[]),
                        patch('lyrics_sources.LyricsOvhProvider.search', return_value=[]),
                        patch('lyrics_sources.YandexLyricsProvider.search', return_value=[])]
        for mock in self.patches: mock.start()
        self.window = module.Main()
        self.real_player = self.window.player
        self.window.player = FakePlayer()

    def tearDown(self):
        self.window.close()
        deadline = time.monotonic() + 3
        while self.window.jobs and time.monotonic() < deadline:
            self.application.processEvents()
        self.assertFalse(self.window.jobs, 'Worker did not finish during shutdown')
        self.window.store.db.close()
        self.window.deleteLater()
        self.application.processEvents()
        for mock in reversed(self.patches): mock.stop()
        self.folder.cleanup()

    def ready(self, viewer='nick'):
        ident = self.window.store.add('https://youtu.be/test', viewer)
        path = Path(self.folder.name) / (ident + '.wav')
        path.write_bytes(b'offline-test-placeholder')
        self.window.store.update(ident, status='Готово', path=str(path), title='Test Song')
        self.window.refresh()
        return ident

    def test_instrumental_switch_keeps_request_position_and_pause(self):
        ident = self.ready()
        window = self.window
        original = window.store.get(ident)['path']
        window.play_row(window.store.get(ident))
        window.player.pause()
        window.player.setPosition(7520)
        alternate = Path(self.folder.name) / 'instrumental.mp3'
        alternate.touch()
        with patch.object(window, 'run_async') as work:
            window.toggle_instrumental()
        work.call_args.args[1](alternate)
        window.player.setPosition(0)
        window.media_status(QMediaPlayer.LoadedMedia)
        self.assertEqual(Path(window.player.source.toLocalFile()), alternate)
        self.assertEqual(window.player.position(), 7520)
        self.assertNotEqual(window.player.playbackState(), QMediaPlayer.PlayingState)
        self.assertEqual(window.current, ident)
        self.assertEqual(window.mix_button.text(), 'Оригинал')
        window.toggle()
        window.toggle_instrumental()
        window.player.setPosition(0)
        window.media_status(QMediaPlayer.LoadedMedia)
        self.assertEqual(Path(window.player.source.toLocalFile()), Path(original))
        self.assertEqual(window.player.position(), 7520)
        self.assertEqual(window.player.playbackState(), QMediaPlayer.PlayingState)

    def test_old_instrumental_job_cannot_switch_new_track(self):
        window = self.window
        first, second = self.ready(), self.ready('second')
        window.play_row(window.store.get(first))
        with patch.object(window, 'run_async') as work:
            window.toggle_instrumental()
        window.play_row(window.store.get(second))
        work.call_args.args[1](Path(self.folder.name) / 'old.mp3')
        self.assertEqual(Path(window.player.source.toLocalFile()), Path(window.store.get(second)['path']))
        self.assertTrue(window.mix_button.isEnabled())

    def test_guilty_knight_uses_every_palette_and_preserves_choice(self):
        window = self.window
        window.interface_style_picker.setCurrentIndex(window.interface_style_picker.findData('guilty_knight'))
        self.assertEqual(window.nav_buttons[0].text(), 'Очередь')
        window.resize(1170, 770)
        for key, palette in module.THEMES.items():
            window.apply_theme(key)
            self.assertIn(palette['accent'], window.styleSheet())
            self.assertFalse(window.centralWidget().grab().isNull())
        self.assertEqual(module.load_config(module.APP)['interface_style'], 'guilty_knight')

    def test_settings_categories_show_their_controls_and_restore_the_workspace(self):
        window = self.window
        window.show()
        window.nav_buttons[3].click()
        controls = {'appearance': window.interface_style_picker, 'stream': window.order_notifications,
                    'telegram': window.private_bot_status, 'music': window.yandex_settings,
                    'updates': window.binary_updates, 'games': window.iq_test_button}
        for key, control in controls.items():
            button, scroll = window.settings_sections[key]
            button.click()
            self.assertIs(window.settings_pages.currentWidget(), scroll)
            self.assertTrue(control.isVisible())
            self.assertEqual(sum(item[0].isChecked() for item in window.settings_sections.values()), 1)
            for other in controls.keys() - {key}:
                self.assertFalse(controls[other].isVisible())
        self.assertFalse(window.review_panel.isVisible())
        self.assertFalse(window.request_panel.isVisible())
        window.open_lyrics_cloud_settings()
        self.assertTrue(window.lyrics_cloud_settings.isVisible())
        self.assertTrue(window.settings_sections['music'][0].isChecked())
        window.nav_buttons[0].click()
        self.assertTrue(window.review_panel.isVisible())
        self.assertTrue(window.request_panel.isVisible())

    def test_portable_y2k_style_uses_all_palettes_at_minimum_size(self):
        window = self.window
        window.show()
        window.resize(1040, 700)
        window.interface_style_picker.setCurrentIndex(window.interface_style_picker.findData('portable_y2k'))
        self.assertEqual(window.workspace_screen.objectName(), 'portableScreen')
        for key, palette in module.THEMES.items():
            window.apply_theme(key)
            self.assertEqual(window.play.ink('#c6f52b').name(), palette['accent'])
            window.open_settings('appearance')
            self.application.processEvents()
            _, scroll = window.settings_sections['appearance']
            self.assertLessEqual(scroll.widget().width(), scroll.viewport().width())
            self.assertFalse(window.grab().isNull())
            window.nav_buttons[0].click()
        self.assertEqual(module.load_config(module.APP)['interface_style'], 'portable_y2k')
        window.interface_style_picker.setCurrentIndex(window.interface_style_picker.findData('classic'))
        self.assertEqual(window.workspace_screen.objectName(), 'metal')

    def test_cloud_bot_connects_from_telegram_settings_and_resumes_with_saved_key(self):
        window = self.window
        window.cfg['client_id'] = 'client-id'
        window.show()
        window.open_settings('telegram')
        _, page = window.settings_sections['telegram']
        button = next(item for item in page.findChildren(QPushButton)
                      if item.text() == 'Подключить облачного бота')
        self.assertTrue(button.isVisible())
        origin = 'https://test-worker.example.com'
        sync_key = 'test-key-' + 'a' * 32
        with patch.object(module, 'CloudTelegram') as cloud, \
             patch.object(module.QInputDialog, 'getText', side_effect=[(origin, True), (sync_key, True)]), \
             patch.object(module.keyring, 'set_password') as save_key:
            cloud.return_value.thread.is_alive.return_value = False
            button.click()
        cloud.return_value.start.assert_called_once()
        save_key.assert_called_once_with(module.SYNC_SERVICE, origin, sync_key)
        config = module.load_config(module.APP)
        self.assertEqual(config['telegram_cloud_origin'], origin)
        self.assertTrue(config['telegram_mp3_enabled'])
        self.assertNotIn(sync_key, (module.APP / 'settings.json').read_text(encoding='utf-8'))
        with patch.object(module.keyring, 'get_password', return_value=sync_key) as read_key, \
             patch.object(window, 'start_cloud_bot') as reconnect:
            window.start_private_bot_if_ready()
        read_key.assert_called_once_with(module.SYNC_SERVICE, origin)
        reconnect.assert_called_once_with(origin, sync_key)

    def test_minigames_settings_buttons_and_iq_full_exit(self):
        self.window.nav_buttons[3].click()
        self.window.settings_sections['games'][0].click()
        self.window.show()
        self.assertTrue(self.window.iq_test_button.isVisible())
        self.assertTrue(self.window.anime_quiz_button.isVisible())
        played = []

        def finish_dialog(dialog):
            played.append(dialog.windowTitle())
            if dialog.iq_test:
                for question in dialog.questions:
                    next(button for button in dialog.options if button.text() == question.distractors[0]).click()
            dialog.reject()
            return dialog.result()

        tray = Mock()
        self.window.background_tray = tray
        self.window.cfg['telegram_keep_running'] = True
        with patch.object(module.QuizDialog, 'exec', finish_dialog), patch.object(module.QApplication, 'quit'):
            self.window.anime_quiz_button.click()
            self.assertTrue(self.window.isVisible())
            self.window.iq_test_button.click()
        self.assertEqual(played, ['Угадай аниме персонажа', 'Тест на IQ'])
        self.assertTrue(self.window.exit_requested)
        self.assertFalse(self.window.isVisible())
        self.assertTrue(self.window.down.stop.is_set())
        tray.hide.assert_called_once()

    def test_release_notes_only_show_after_updating_and_are_saved_on_close(self):
        current = module.VERSION
        self.assertEqual(module.load_config(module.APP)['last_release_notes_version'], current)
        self.window.show()
        self.application.processEvents()
        self.assertFalse(self.window.findChildren(QDialog))
        self.window.hide()

        def start(expected):
            window = module.Main()
            try:
                window.show()
                self.application.processEvents()
                dialogs = [dialog for dialog in window.findChildren(QDialog) if dialog.isVisible()]
                self.assertEqual(len(dialogs), int(expected))
                if dialogs:
                    self.assertNotEqual(module.load_config(module.APP).get('last_release_notes_version'), module.VERSION)
                    self.assertEqual(dialogs[0].windowTitle(), 'Что нового в TwitchTune')
                    changes = dialogs[0].findChild(module.QPlainTextEdit).toPlainText()
                    self.assertEqual(changes, module.notes_text(module.VERSION))
                    buttons = dialogs[0].findChild(module.QDialogButtonBox)
                    buttons.button(module.QDialogButtonBox.Close).click()
                    self.assertEqual(module.load_config(module.APP)['last_release_notes_version'], module.VERSION)
                    window.hide()
                    window.show()
                    self.application.processEvents()
                    self.assertFalse(any(dialog.isVisible() for dialog in window.findChildren(QDialog)))
            finally:
                window.close()
                window.store.db.close()

        module.save_config(module.APP, {'volume': 45})
        start(True)
        start(False)
        self.assertEqual(module.load_config(module.APP)['volume'], 45)
        major, minor, patch_number = map(int, current.split('.'))
        previous = '0.0.0'
        following = f'{major}.{minor}.{patch_number + 1}'
        with patch.object(module, 'VERSION', previous):
            start(False)
        with patch.object(module, 'VERSION', following), patch.object(module, 'notes_text', return_value='Новый выпуск'):
            start(True)
        self.assertEqual(module.load_config(module.APP)['last_release_notes_version'], following)

    def test_new_twitch_request_notifies_once_and_manual_add_is_silent(self):
        event = dict(id='track-notice', user_name='Viewer', user_id='42',
                     user_input='https://youtu.be/request', reward={'id': 'track'})
        with patch.object(self.window.order_notifications, 'notify') as notify:
            self.window.redeem(event)
            self.window.redeem(event)
            self.window.redeem(dict(event, id='invalid', user_input='no link'))
            self.window.url.setText('https://youtu.be/manual')
            self.window.add_manual()
            self.window.refresh()
        notify.assert_called_once()
        self.assertEqual(len(self.window.store.rows('active')), 2)

    def test_accepted_telegram_mp3_notifies_without_sending_it_to_downloader(self):
        client = SimpleNamespace(stop=Event(), accept_reward=Mock(side_effect=['track-id', None]))
        event = dict(id='mp3-notice', user_name='Viewer', user_id='42',
                     user_input='TT-12345678', reward={'id': 'track'})
        self.window.telegram_orders = client
        with patch.object(self.window.order_notifications, 'notify') as notify:
            self.window.redeem(event)
            self.window.redeem(event)
        notify.assert_called_once()
        self.assertEqual(client.accept_reward.call_args.args[1], 'TT-12345678')
        self.assertEqual(self.window.down.submitted, [])

    def test_order_sound_copies_custom_file_and_plays_consecutive_alerts_separately(self):
        from order_notifications import DEFAULT_SOUND
        alerts = self.window.order_notifications
        custom = Path(self.folder.name) / 'Мой звук.mp3'
        custom.write_bytes((Path(__file__).parent / 'fixtures' / 'silence-6s.mp3').read_bytes())
        alerts.player = Mock()
        alerts.player.source.return_value = QUrl()
        with patch.object(module.QFileDialog, 'getOpenFileName', return_value=(str(custom), '')):
            alerts.choose_sound()
        copied = alerts.custom_sound()
        self.assertEqual(copied.read_bytes(), custom.read_bytes())
        self.assertEqual(module.load_config(module.APP)['order_sound_name'], custom.name)
        custom.unlink()

        player = self.window.player
        player.play()
        alerts.notify()
        alerts.notify()
        self.assertEqual(alerts.player.play.call_count, 1)
        alerts.player.setSource.assert_called_with(QUrl.fromLocalFile(str(copied)))
        alerts.player.source.return_value = QUrl.fromLocalFile(str(copied))
        alerts.media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
        self.application.processEvents()
        self.assertEqual(alerts.player.play.call_count, 2)
        alerts.player.setPosition.assert_called_once_with(0)
        self.assertEqual(player.playbackState(), QMediaPlayer.PlayingState)

        alerts.enabled.setChecked(False)
        alerts.notify()
        self.assertEqual(alerts.player.play.call_count, 2)
        self.assertFalse(module.load_config(module.APP)['order_sound_enabled'])
        alerts.reset_sound()
        alerts.player.source.return_value = QUrl()
        alerts.enqueue()
        alerts.player.setSource.assert_called_with(QUrl.fromLocalFile(str(DEFAULT_SOUND)))
        self.assertEqual(alerts.player.play.call_count, 3)

    def test_local_mp3_batch_import_keeps_playback_and_skips_network_downloader(self):
        current = self.ready()
        self.window.next_track()
        self.window.viewer.setText('mp3_viewer')
        fixture = str(Path(__file__).parent / 'fixtures' / 'silence-6s.mp3')
        bad = Path(self.folder.name) / 'bad.mp3'
        bad.write_text('broken')
        with patch.object(module.QFileDialog, 'getOpenFileNames', return_value=([fixture, str(bad)], 'MP3')), \
                patch.object(module.QMessageBox, 'warning') as warning:
            self.window.choose_local_mp3()
            deadline = time.monotonic() + 4
            while self.window.jobs and time.monotonic() < deadline:
                self.application.processEvents()
            self.assertFalse(self.window.jobs)
            warning.assert_called_once()
        imported = [row for row in self.window.store.rows() if row['source'] == 'MP3']
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0]['viewer'], 'mp3_viewer')
        self.assertEqual(self.window.current, current)
        self.assertEqual(self.window.selected()['id'], imported[0]['id'])
        self.assertEqual(self.window.down.submitted, [])
        self.assertTrue(self.window.import_mp3_button.isEnabled())

    def test_cancel_mp3_picker_does_not_add_jobs_or_requests(self):
        with patch.object(module.QFileDialog, 'getOpenFileNames', return_value=([], '')):
            self.window.choose_local_mp3()
        self.assertEqual(self.window.store.rows(), [])
        self.assertEqual(self.window.jobs, [])

    def donation_client(self,provider='donatex'):
        client=SimpleNamespace(provider=provider)
        self.window.donation_settings.active[provider]=client
        return client

    def test_live_donation_goes_first_after_playing_track_without_duplicate(self):
        from test_donations import raw_donation
        current=self.ready('current');other=self.ready('ordinary')
        self.window.next_track()
        self.window.player.pause()
        client=self.donation_client()
        with patch.object(self.window.order_notifications, 'notify') as notify:
            self.window.donation_settings.handle(client,'donation',('account',raw_donation()))
            self.window.donation_settings.handle(client,'donation',('account',raw_donation()))
        notify.assert_called_once()
        rows=self.window.store.rows('active')
        self.assertEqual(len(rows),3)
        self.assertEqual([r['id'] for r in rows][::2],[current,other])
        self.assertEqual(rows[1]['donation_provider'],'donatex')
        self.assertEqual(self.window.current,current)
        self.assertEqual(self.window.player.playbackState(),QMediaPlayer.PausedState)
        self.assertEqual(self.window.down.submitted,[rows[1]['id']])

    def test_donation_waits_for_capacity_then_enters_before_normal_queue(self):
        from test_donations import raw_donation
        for i in range(100):self.window.store.add('https://youtu.be/test'+str(i),'viewer')
        client=self.donation_client()
        self.window.donation_settings.handle(client,'donation',('account',raw_donation()))
        self.assertEqual(self.window.store.donation_pending_count(),1)
        first=self.window.store.rows()[0]['id']
        self.window.store.rate(first,8);self.window.store.finish(first)
        self.window.donation_settings.process_pending()
        self.assertEqual(self.window.store.donation_pending_count(),0)
        self.assertEqual(self.window.store.rows('active')[0]['donation_provider'],'donatex')

    def test_next_track_waits_for_paid_download_and_resumes_when_ready(self):
        from test_donations import event
        ordinary=self.ready('ordinary');paid=event()
        ident=self.window.store.add(paid['url'],paid['viewer'],redemption=paid['event_key'],donation=paid)
        self.window.next_track()
        self.assertIsNone(self.window.current)
        self.assertTrue(self.window.waiting_paid)
        path=Path(self.folder.name)/'paid.wav';path.write_bytes(b'offline-placeholder')
        self.window.store.update(ident,status='Готово',path=str(path))
        self.window.handle_event('queue',None)
        self.assertEqual(self.window.current,ident)
        self.assertNotEqual(self.window.current,ordinary)

    def test_donated_album_is_one_prioritized_request(self):
        from test_donations import raw_donation
        from test_albums import album_metadata
        self.ready('ordinary')
        client=self.donation_client()
        with patch('donation_settings.catalog',return_value=album_metadata()):
            self.window.donation_settings.handle(client,'donation',('account',raw_donation(amount=400,message='https://music.yandex.ru/album/123')))
            deadline=time.monotonic()+4
            while self.window.jobs and time.monotonic()<deadline:self.application.processEvents()
        rows=self.window.store.rows('active')
        self.assertEqual(len(rows),2)
        self.assertEqual((rows[0]['source'],rows[0]['donation_priority']),('Альбом',1))
        self.assertEqual(self.window.store.donation_pending_count(),0)
        self.assertEqual(len(self.window.store.album_tracks(rows[0]['album_id'])),2)

    def test_stale_donation_client_cannot_add_orders(self):
        from test_donations import raw_donation
        old=SimpleNamespace(provider='donatex')
        self.donation_client()
        self.window.donation_settings.handle(old,'donation',('account',raw_donation()))
        self.assertEqual(self.window.store.rows(),[])

    def test_da_history_selection_adds_only_checked_orders_and_deduplicates_live_delivery(self):
        from donation_settings import DonationHistoryDialog
        from test_donations import raw_donation
        from PySide6.QtCore import Qt
        old=raw_donation('old',message='old message',created_at='2024-05-13 00:03:54')
        youtube=raw_donation('youtube',created_at='2026-11-06 12:00:00',message='https://www.youtube.com/watch?v=V87frW4x250')
        yandex=raw_donation('yandex',created_at='2026-11-06 19:22:40',message='https://music.yandex.ru/album/42437247/track/143886429?utm_source=web&utm_medium=copy_link')
        ordinary=self.ready('ordinary');client=self.donation_client('donationalerts')
        dialog=DonationHistoryDialog([old,youtube,yandex],'account',self.window)
        self.assertEqual(dialog.selected_events(),[]);self.assertEqual(len(dialog.events),2)
        for item,_ in dialog.events:item.setCheckState(0,Qt.Checked)
        panel=self.window.donation_settings
        panel.import_da_history(client,dialog.selected_events())
        panel.import_da_history(client,dialog.selected_events())
        panel.handle(client,'donation',('account',youtube))
        rows=self.window.store.rows('active')
        self.assertEqual(len(rows),3);self.assertEqual(rows[-1]['id'],ordinary)
        self.assertEqual([r['donation_provider'] for r in rows[:2]],['donationalerts']*2)
        self.assertEqual(len(self.window.down.submitted),2)
        self.assertIn('уже обработано: 2',panel.da_history_status.text())
        dialog.deleteLater()

    def test_da_history_result_from_disconnected_client_is_ignored(self):
        from test_donations import event
        old=self.donation_client('donationalerts');self.donation_client('donationalerts')
        self.window.donation_settings.import_da_history(old,[event(provider='donationalerts')])
        self.assertEqual(self.window.store.rows(),[])

    def test_da_history_displays_all_rejected_rows_with_full_message_and_actual_reason(self):
        from donation_settings import DonationHistoryDialog
        from test_donations import raw_donation
        records=[raw_donation('no-link',message='hello'),raw_donation('cheap',amount=100),
                 raw_donation('wrong-type',name='custom'),raw_donation('ok',is_test='0')]
        dialog=DonationHistoryDialog(records,'account',self.window)
        self.assertEqual(dialog.list.topLevelItemCount(),4)
        self.assertEqual(len(dialog.events),1)
        item=dialog.list.topLevelItem(2);dialog.list.setCurrentItem(item)
        self.assertIn('Тип события: custom',dialog.details.toPlainText())
        self.assertIn("name='custom'",dialog.details.toPlainText())
        self.assertIn('https://youtu.be/test',dialog.details.toPlainText())
        self.assertEqual(dialog.selected_events(),[])
        dialog.deleteLater()

    def test_rejected_live_event_logs_the_reason_once_without_adding_a_song(self):
        from test_donations import raw_donation
        client=self.donation_client();raw=raw_donation(name='custom')
        panel=self.window.donation_settings
        for _ in range(2):panel.handle(client,'donation',('account',raw))
        self.assertEqual(self.window.store.rows(),[])
        self.assertEqual(self.window.log.toPlainText().count('Тип события: custom'),1)

    def test_actual_da_donations_history_can_be_selected_and_added_to_queue(self):
        from donation_settings import DonationHistoryDialog
        from test_donations import raw_donation
        from PySide6.QtCore import Qt
        client=self.donation_client('donationalerts');ordinary=self.ready('ordinary')
        raw=raw_donation('900000001',name='Donations',message_type='text',amount=200,
                         message='https://music.yandex.ru/album/19792517/track/96567677?utm_source=web&utm_medium=copy_link')
        dialog=DonationHistoryDialog([raw],'account',self.window)
        self.assertEqual(len(dialog.events),1)
        dialog.events[0][0].setCheckState(0,Qt.Checked)
        self.window.donation_settings.import_da_history(client,dialog.selected_events())
        rows=self.window.store.rows('active')
        self.assertEqual(len(rows),2);self.assertEqual(rows[-1]['id'],ordinary)
        self.assertEqual(rows[0]['viewer'],'viewer')
        self.assertEqual(rows[0]['donation_provider'],'donationalerts')
        self.assertEqual(self.window.down.submitted,[rows[0]['id']])
        dialog.deleteLater()

    def test_actual_da_donations_live_publication_adds_once_without_interrupting_player(self):
        from donation_clients import DonationClient
        from test_donations import raw_donation
        current=self.ready('current');self.window.next_track()
        panel=self.window.donation_settings
        client=DonationClient('donationalerts','fake-test-token',lambda kind,data:panel.handle(client,kind,data))
        client.account='account';client.channel='$alerts:donation_account';panel.active[client.provider]=client
        packet=dict(result=dict(channel=client.channel,data=dict(data=raw_donation(name='Donations'))))
        client.da_publication(packet);client.da_publication(packet)
        rows=self.window.store.rows('active')
        self.assertEqual(len(rows),2);self.assertEqual(self.window.current,current)
        self.assertEqual(rows[1]['donation_provider'],'donationalerts')
        self.assertEqual(self.window.down.submitted,[rows[1]['id']])

    def test_donation_prices_persist_and_below_minimum_receipt_is_skipped_permanently(self):
        import json
        from test_donations import raw_donation
        panel=self.window.donation_settings;client=self.donation_client()
        raw=raw_donation('cheap',amount='199.99')
        panel.handle(client,'donation',('account',raw))
        self.assertEqual(self.window.store.rows(),[])
        self.assertEqual(self.window.store.donation_pending_count(),0)
        self.assertIn('ниже минимума',self.window.log.toPlainText())
        panel.price.setValue(50)
        self.assertIn('2 — 100 ₽',panel.price_examples.text())
        self.assertEqual(json.loads((Path(self.folder.name)/'settings.json').read_text())['donation_track_price'],50)
        panel.handle(client,'donation',('account',raw))
        self.assertEqual(self.window.store.rows(),[])
        panel.handle(client,'donation',('account',raw_donation('new',amount=100,message='https://youtu.be/one https://youtu.be/two https://youtu.be/three')))
        rows=self.window.store.rows('active')
        self.assertEqual(len(rows),2);self.assertEqual(len(self.window.down.submitted),2)
        self.assertEqual([r['url'] for r in rows],['https://youtu.be/one','https://youtu.be/two'])

    def test_underpaid_album_is_not_imported_or_downloaded(self):
        from test_donations import raw_donation
        from test_albums import album_metadata
        client=self.donation_client()
        with patch('donation_settings.catalog',return_value=album_metadata()):
            self.window.donation_settings.handle(client,'donation',('account',raw_donation(amount=200,message='https://music.yandex.ru/album/123')))
            deadline=time.monotonic()+4
            while self.window.jobs and time.monotonic()<deadline:self.application.processEvents()
        self.assertEqual(self.window.store.rows(),[])
        self.assertEqual(self.window.down.submitted,[])
        self.assertEqual(self.window.store.donation_pending_count(),0)

    def test_donatex_token_never_goes_to_plain_settings(self):
        fake=SimpleNamespace(provider='donatex',start=unittest.mock.Mock(),close=unittest.mock.Mock(),alive=lambda:False)
        panel=self.window.donation_settings
        panel.dx_token.setText('private-test-token')
        with patch('donation_settings.save_token',return_value=True) as save,patch('donation_settings.DonationClient',return_value=fake):
            panel.connect_dx()
        self.assertEqual(panel.dx_token.text(),'')
        save.assert_called_once_with('donatex','private-test-token')
        self.assertNotIn('private-test-token',(Path(self.folder.name)/'settings.json').read_text())
        with patch('donation_settings.forget_token'):
            panel.disconnect('donatex')
        fake.close.assert_called_once()

    def ready_album(self):
        from albums import create_album
        from test_albums import album_metadata
        album, ids = create_album(self.window.store, module.APP/'Альбомы', album_metadata(), 'album_viewer')
        for ident in ids:
            row = self.window.store.get(ident)
            path = Path(row['album_folder'])/(ident+'.mp3')
            path.write_bytes(b'offline-test-placeholder')
            self.window.store.update(ident, status='Готово', path=str(path))
        self.window.store.update_album_progress(album)
        self.window.refresh()
        return album, ids, self.window.store.album_request(album)

    def test_whole_album_plays_in_order_and_gets_one_rating_in_history(self):
        album, ids, parent = self.ready_album()
        next_id = self.ready('next_viewer')
        self.window.albums_panel.open_album(album)
        self.assertEqual(self.window.selected()['id'], parent['id'])
        for slider in self.window.criterion_sliders.values(): slider.setValue(4)
        self.window.next_track()
        self.assertEqual(self.window.current, parent['id'])
        self.assertEqual(self.window.playing_track_id(), ids[0])
        self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertEqual(self.window.current, parent['id'])
        self.assertEqual(self.window.playing_track_id(), ids[1])
        self.assertEqual(self.window.history_list.count(), 0)
        self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertIsNone(self.window.current)
        self.assertEqual(self.window.store.get(next_id)['status'],'Готово')
        self.assertEqual(self.window.store.get(parent['id'])['status'], 'Ждёт оценки')
        self.assertEqual(self.window.history_list.count(), 0)
        self.assertTrue(all(slider.score() == 4 for slider in self.window.criterion_sliders.values()))
        self.window.save_rating()
        self.assertIsNone(self.window.current)
        self.assertEqual(self.window.history_list.count(), 1)
        self.assertEqual(self.window.store.get(parent['id'])['rating'], 44)
        self.assertTrue(all(self.window.store.get(i)['rating'] is None for i in ids))
        self.assertEqual(len(self.window.store.viewer_tracks(parent['viewer_key'])), 1)
        for index in range(self.window.profiles.count()):
            if self.window.profiles.item(index).data(Qt.UserRole)['viewer_key']==parent['viewer_key']:
                self.window.profiles.setCurrentRow(index)
                break
        text=self.window.profile_history.item(0).text()
        self.assertIn('Альбом · ',text)
        self.assertIn('44/66',text)
        for label in ('Текст:', 'Бит:', 'Флоу:', 'Вайб:', 'Сведение / мастеринг:'):
            self.assertNotIn('\n'+label,text)

    def test_album_skip_waits_for_one_review_and_never_queues_child_tracks(self):
        album, ids, parent = self.ready_album()
        self.window.next_track()
        self.window.skip_current()
        self.assertIsNone(self.window.current)
        self.assertEqual(self.window.store.get(parent['id'])['status'], 'Ждёт оценки')
        self.window.next_track()
        self.assertIsNone(self.window.current)
        self.assertEqual(len(self.window.store.rows()), 1)
        self.window.albums_panel.open_album(album)
        for slider in self.window.criterion_sliders.values(): slider.setValue(6)
        self.window.save_rating()
        self.assertEqual(self.window.store.get(parent['id'])['status'], 'Пропущено')

    def test_album_card_and_details_show_cover_and_requesting_viewer(self):
        from PySide6.QtGui import QImage, QColor
        album, ids, parent = self.ready_album()
        cover=Path(parent['album_folder'])/'album.png'
        image=QImage(32,32,QImage.Format_RGB32);image.fill(QColor('red'));image.save(str(cover))
        self.window.store.update(parent['id'],cover_path=str(cover))
        self.window.albums_panel.refresh()
        item=self.window.albums_panel.list.item(0)
        self.assertIn('От: album_viewer',item.text())
        self.assertFalse(item.icon().isNull())
        self.window.albums_panel.open_album(album)
        self.assertEqual(self.window.albums_panel.viewer.text(),'От: album_viewer')
        self.assertFalse(self.window.albums_panel.cover.pixmap().isNull())

    def test_delete_album_button_targets_open_album_and_keeps_other_request(self):
        album, ids, parent=self.ready_album()
        other=self.ready('other')
        self.window.list.setCurrentRow(1)
        self.window.albums_panel.open_album(album)
        self.window.tabs.setCurrentIndex(4)
        with patch.object(module.QMessageBox,'question',return_value=module.QMessageBox.No):
            self.window.albums_panel.delete_button.click()
        self.assertIsNotNone(self.window.store.get(parent['id']))
        self.assertTrue(Path(parent['album_folder']).exists())
        with patch.object(module.QMessageBox,'question',return_value=module.QMessageBox.Yes):
            self.window.albums_panel.delete_button.click()
        self.assertIsNone(self.window.store.get(parent['id']))
        self.assertTrue(all(self.window.store.get(i) is None for i in ids))
        self.assertIsNotNone(self.window.store.get(other))
        self.assertFalse(Path(parent['album_folder']).exists())
        self.assertEqual(self.window.albums_panel.stack.currentIndex(),0)

    def test_deleting_playing_album_advances_and_closes_child_lyrics(self):
        album,ids,parent=self.ready_album()
        other=self.ready('other')
        self.window.next_track()
        lyrics=SimpleNamespace(row=self.window.store.get(ids[0]),reject=unittest.mock.Mock())
        self.window.lyrics_window=lyrics
        with patch.object(module.QMessageBox,'question',return_value=module.QMessageBox.Yes):
            self.window.delete_album(album)
        lyrics.reject.assert_called_once()
        self.window.lyrics_window=None
        self.assertEqual(self.window.current,other)
        self.assertFalse(Path(parent['album_folder']).exists())

    def test_profile_shows_one_average_for_legacy_and_new_ratings(self):
        first,second=self.ready('same'),self.ready('same')
        self.window.store.rate(first,1)
        self.window.store.rate_criteria(second,dict(text=6,beat=6,flow=6,vibe=6,mix=6))
        self.window.refresh()
        self.assertIn('Средний балл: 38.50/66',self.window.profiles.item(0).text())
        self.assertNotIn('Старые:',self.window.profiles.item(0).text())

    def test_twitch_album_import_and_refund_remove_whole_request_and_folder(self):
        from test_albums import album_metadata
        event = dict(id='album-redemption', user_name='viewer', user_id='123',
                     user_input='https://music.yandex.ru/album/123', reward=dict(id='album-reward', title='Album'))
        with patch.object(module, 'catalog', return_value=album_metadata()):
            self.window.redeem(event)
            deadline=time.monotonic()+4
            while self.window.jobs and time.monotonic()<deadline:self.application.processEvents()
        row=self.window.store.get_redemption('album-redemption')
        self.assertIsNotNone(row)
        self.assertEqual(row['source'],'Альбом')
        children=self.window.store.album_tracks(row['album_id'])
        self.assertEqual(len(children),2)
        self.assertEqual(self.window.down.submitted,[r['id'] for r in children])
        self.window.redemption_updated(dict(event,status='canceled'))
        self.assertEqual(self.window.store.rows('all'),[])
        self.assertFalse(Path(row['album_folder']).exists())

    def test_twitch_cancel_during_album_catalog_cannot_revive_request(self):
        from test_albums import album_metadata
        event = dict(id='pending-album', user_name='viewer', user_input='https://music.yandex.ru/album/123', reward=dict(id='r'))
        with patch.object(module,'catalog',return_value=album_metadata()):
            self.window.redeem(event)
            self.window.redemption_updated(dict(event,status='canceled'))
            deadline=time.monotonic()+4
            while self.window.jobs and time.monotonic()<deadline:self.application.processEvents()
        self.assertEqual(self.window.store.rows('all'),[])
        self.assertEqual(self.window.store.albums(),[])
        self.assertEqual(self.window.down.submitted,[])

    def test_soundcloud_short_links_preserve_twitch_album_and_single_track_orders(self):
        from test_albums import album_metadata
        ordinary = self.ready('ordinary')
        self.window.cfg['priority_reward_ids'] = ['music']
        self.window.active_reward_limits = {'music': 5400}
        short_album = 'https://on.soundcloud.com/albumCode'
        short_track = 'https://on.soundcloud.com/trackCode'
        album_url = 'https://soundcloud.com/artist/sets/album'
        track_url = 'https://soundcloud.com/artist/track'
        api_track = 'https://api-v2.soundcloud.com/tracks/123'
        album = dict(album_metadata(), url=album_url, source='SoundCloud',
                     tracks=[dict(url=api_track, title='One')])
        targets = {short_album: album_url, short_track: track_url}
        with patch.object(module, 'resolve_shared_soundcloud', side_effect=lambda url, **_: targets[url]), \
                patch.object(module, 'catalog', return_value=album) as loader:
            for ident, url in (('album', short_album), ('track', short_track)):
                self.window.redeem(dict(id=ident, user_input=url, user_id='123', user_name='Viewer',
                                        reward={'id': 'music'}))
            deadline = time.monotonic() + 4
            while self.window.jobs and time.monotonic() < deadline:
                self.application.processEvents()
        loader.assert_called_once()
        self.assertEqual(loader.call_args.args[0], album_url)
        parent = self.window.store.get_redemption('album')
        track = self.window.store.get_redemption('track')
        self.assertEqual(parent['source'], 'Альбом')
        self.assertEqual(track['url'], track_url)
        self.assertEqual((parent['reward_priority'], track['reward_priority']), (1, 1))
        self.assertEqual(self.window.store.rows('active')[-1]['id'], ordinary)
        children = self.window.store.album_tracks(parent['album_id'])
        self.assertEqual([row['url'] for row in children], [api_track])
        self.assertCountEqual(self.window.down.submitted, [children[0]['id'], track['id']])

    def test_last_song_ends_and_skip_does_not_repeat_it(self):
        ident = self.ready()
        self.window.next_track()
        self.assertEqual(self.window.current, ident)
        self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertIsNone(self.window.current)
        self.assertEqual(self.window.store.get(ident)['status'], 'Ждёт оценки')
        self.window.play_row(self.window.store.get(ident))
        self.window.skip_current()
        self.assertIsNone(self.window.current)
        self.assertEqual(self.window.store.get(ident)['status'], 'Ждёт оценки')

    def test_natural_end_stops_with_next_ready_then_manual_next_starts_it(self):
        first,second=self.ready('first'),self.ready('second')
        self.window.next_track();self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertIsNone(self.window.current)
        self.assertFalse(self.window.waiting_paid)
        self.assertEqual(self.window.player.playbackState(),QMediaPlayer.StoppedState)
        self.assertEqual(self.window.store.get(first)['status'],'Ждёт оценки')
        self.assertEqual(self.window.store.get(second)['status'],'Готово')
        self.window.handle_event('queue',None)
        self.assertIsNone(self.window.current)
        self.window.skip_current()
        self.assertEqual(self.window.current,second)

    def test_skip_plays_next_and_previous_really_goes_back(self):
        first, second = self.ready('a'), self.ready('b')
        self.window.next_track()
        self.window.skip_current()
        self.assertEqual(self.window.current, second)
        self.assertEqual(self.window.store.get(first)['status'], 'Ждёт оценки')
        self.window.store.update(first, status='Прослушано')
        self.window.previous()
        self.assertEqual(self.window.current, first)
        self.assertEqual(self.window.store.get(second)['status'], 'Ждёт оценки')
        playing = [r for r in self.window.store.rows() if r['status'] == 'Играет']
        self.assertEqual(len(playing), 1)

    def test_overlay_save_once_and_refresh_after_main_edit(self):
        from overlay_settings import defaults
        from ratings import CRITERIA
        ident = self.ready()
        self.window.list.setCurrentRow(0)
        self.window.next_track()
        manager = self.window.overlay_manager
        config = defaults()
        config['widgets']['rating'].update(enabled=True, hotkey='')
        config['master'] = ''
        manager.apply(config)
        manager.toggle('rating')
        widget = manager.windows['rating']
        self.window.comment.setText('Черновик')
        for i, (key, _) in enumerate(CRITERIA):
            widget.set_score(key, 4, i)
        with patch.object(self.window, 'flush_twitch_completions') as flush:
            widget.save_button.click()
            widget.save_button.click()
            widget.save()
            flush.assert_called_once()
        self.assertEqual(self.window.comment.text(), 'Черновик')
        self.assertEqual(self.window.store.get(ident)['comment'], '')
        for slider in self.window.criterion_sliders.values():
            slider.setValue(5)
        self.window.save_rating()
        self.assertEqual(set(widget.values.values()), {5})
        self.assertFalse(widget.save_button.isEnabled())
        widget.set_score('beat', 2, 1)
        for slider in self.window.criterion_sliders.values():
            slider.setValue(6)
        self.window.save_rating()
        self.assertTrue(widget.stale)
        widget.save()
        self.assertEqual(set(widget.values.values()), {6})
        self.assertEqual(self.window.store.get(ident)['rating'], 66)

    def test_overlay_saves_exact_album_child_using_main_rating_workflow(self):
        from overlay_model import RatingTarget
        from ratings import CRITERIA
        album,ids,parent=self.ready_album()
        unrelated=self.ready('unrelated')
        self.window.list.setCurrentRow(0)
        self.window.play_album_at(album,0)
        manager=self.window.overlay_manager
        manager.update_state()
        self.assertEqual(manager.state.rating,RatingTarget(parent['id'],ids[0]))
        with patch.object(self.window,'flush_twitch_completions') as flush:
            self.assertEqual(manager.save_rating(manager.state.rating,{k:5 for k,_ in CRITERIA},True),55)
            flush.assert_called_once()
        self.assertEqual(self.window.store.get(ids[0])['rating'],55)
        self.assertIsNone(self.window.store.get(parent['id'])['rating'])
        self.assertIsNone(self.window.store.get(unrelated)['rating'])
        self.window.play_album_at(album,1)
        with self.assertRaises(ValueError):
            manager.save_rating(RatingTarget(parent['id'],ids[0]),{k:1 for k,_ in CRITERIA},True)
        self.assertIsNone(self.window.store.get(ids[1])['rating'])

    def test_rating_stays_with_selected_track_when_playback_advances(self):
        first, second = self.ready('a'), self.ready('b')
        self.window.list.setCurrentRow(0)
        self.window.next_track()
        for slider in self.window.criterion_sliders.values():
            slider.setValue(4)
        self.window.comment.setText('Первый трек')
        self.window.skip_current()
        self.assertEqual(self.window.current, second)
        self.assertEqual(self.window.selected()['id'], first)
        self.window.save_rating()
        self.assertEqual(self.window.store.get(first)['rating'], 44)
        self.assertEqual(self.window.store.get(first)['comment'], 'Первый трек')
        self.assertIsNone(self.window.store.get(second)['rating'])

    def test_review_draft_survives_background_refresh_and_persists(self):
        ident = self.ready()
        self.window.list.setCurrentRow(0)
        for slider in self.window.criterion_sliders.values(): slider.setValue(6)
        self.window.comment.setText('Мой комментарий')
        self.window.handle_event('queue', None)
        self.assertEqual(self.window.comment.text(), 'Мой комментарий')
        self.window.save_rating()
        self.assertEqual(self.window.store.get(ident)['rating'], 66)
        self.assertIn('66.00/66', self.window.profiles.item(0).text())
        self.window.select_history_track(self.window.profile_history.item(0))
        self.assertEqual(self.window.selected()['id'], ident)
        self.assertEqual(self.window.comment.text(), 'Мой комментарий')

    def test_rating_slider_drag_updates_score_and_readout(self):
        self.ready()
        self.window.list.setCurrentRow(0)
        self.window.show()
        self.application.processEvents()
        slider = self.window.criterion_sliders['beat']
        self.assertEqual((slider.minimum(), slider.maximum()), (1, 6))
        self.assertIsNone(slider.score())
        self.assertEqual(self.window.criterion_values['beat'].text(), '—')
        left = QPoint(5, slider.height() // 2)
        right = QPoint(slider.width() - 3, left.y())
        QTest.mousePress(slider, Qt.LeftButton, pos=left)
        self.assertEqual(slider.score(), 1)
        QTest.mouseMove(slider, right)
        QTest.mouseRelease(slider, Qt.LeftButton, pos=right)
        self.assertEqual(slider.score(), 6)
        self.assertEqual(self.window.criterion_values['beat'].text(), '6')
        self.assertFalse(self.window.save_rating_btn.isEnabled())

    def test_editing_old_review_comment_preserves_rating_until_scores_change(self):
        from ratings import details

        ident = self.ready()
        old_scores = dict.fromkeys(self.window.criterion_sliders, 7)
        self.window.store.rate_criteria(ident, old_scores, maximum=10)
        self.window.refresh()
        self.window.list.setCurrentRow(0)
        self.assertEqual(self.window.rating_total.text(), '48 / 66')
        self.assertEqual(self.window.criterion_sliders['text'].score(), 4)
        self.window.comment.setText('Комментарий')
        self.window.save_rating()
        stored = self.window.store.get(ident)
        self.assertEqual(stored['rating'], 48)
        self.assertEqual(stored['comment'], 'Комментарий')
        self.assertEqual(details(stored)['scores'], old_scores)
        self.window.criterion_sliders['beat'].setValue(6)
        self.window.save_rating()
        stored = self.window.store.get(ident)
        self.assertEqual(stored['rating'], 48)
        self.assertEqual(details(stored)['version'], 1)
        self.assertEqual(details(stored)['scores']['beat'], 6)

    def test_beat_mode_uses_its_own_criteria_and_keeps_track_draft(self):
        from ratings import details, review_mode, summary

        ident = self.ready()
        legacy_scores = dict.fromkeys(('melody', 'groove', 'drums', 'bass', 'arrangement', 'mix'), 6)
        self.window.store.rate_criteria(ident, legacy_scores, False, mode='beat')
        self.window.refresh()
        self.window.list.setCurrentRow(0)
        self.window.criterion_sliders['beat'].setValue(5)
        self.window.review_mode_buttons['beat'].click()
        self.assertEqual(self.window.rating_mode, 'beat')
        self.assertTrue(self.window.text_rating_enabled.isHidden())
        self.assertTrue(all(slider.maximum() == 6 for slider in self.window.beat_sliders.values()))
        for slider in self.window.beat_sliders.values():
            slider.setValue(6)
        self.window.review_mode_buttons['track'].click()
        self.assertEqual(self.window.criterion_sliders['beat'].score(), 5)
        self.assertFalse(self.window.save_rating_btn.isEnabled())
        self.window.review_mode_buttons['beat'].click()
        self.window.refresh()
        self.assertEqual(self.window.rating_total.text(), '66 / 66')
        self.window.save_rating()
        row = self.window.store.get(ident)
        self.assertEqual(review_mode(details(row)), 'beat')
        self.assertIn('Ударные: 6/6', summary(row))
        self.window.load_rating()
        self.assertEqual(self.window.rating_mode, 'beat')
        self.assertEqual(self.window.beat_sliders['melody'].score(), 6)

    def test_combined_rating_refresh_and_switch_preserve_shared_scores(self):
        from ratings import details, review_mode

        ident = self.ready()
        self.window.list.setCurrentRow(0)
        for key in ('text', 'flow', 'vibe', 'mix'):
            self.window.criterion_sliders[key].setValue(4)
        self.window.review_mode_buttons['combined'].click()
        for key in ('melody', 'groove', 'drums', 'bass', 'arrangement'):
            self.window.combined_sliders[key].setValue(5)
        self.window.refresh()
        self.assertEqual(self.window.rating_mode, 'combined')
        self.assertEqual(self.window.combined_sliders['flow'].score(), 4)
        self.window.review_mode_buttons['track'].click()
        self.assertEqual(self.window.criterion_sliders['flow'].score(), 4)
        self.window.criterion_sliders['flow'].setValue(6)
        self.window.review_mode_buttons['combined'].click()
        self.assertEqual(self.window.combined_sliders['flow'].score(), 6)
        for slider in self.window.combined_sliders.values():
            slider.setValue(6)
        self.window.combined_sliders['text'].setValue(4)
        self.window.text_rating_enabled.setChecked(False)
        self.window.refresh()
        self.assertFalse(self.window.text_rating_enabled.isChecked())
        self.assertEqual(self.window.rating_total.text(), '66 / 66')
        self.window.save_rating()
        review = details(self.window.store.get(ident))
        self.assertEqual(review_mode(review), 'combined')
        self.assertFalse(review['text_enabled'])
        self.assertEqual(review['scores']['text'], 4)
        self.window.load_rating()
        self.assertEqual(self.window.combined_sliders['text'].score(), 4)
        self.assertEqual(self.window.combined_sliders['melody'].score(), 6)

    def test_shared_scores_survive_legacy_beat_mode_switches(self):
        ident = self.ready()
        self.window.store.rate_criteria(ident, dict.fromkeys(('melody', 'groove', 'drums', 'bass', 'arrangement', 'mix'), 5), False, mode='beat')
        self.window.refresh()
        self.window.review_mode_buttons['combined'].click()
        self.window.combined_sliders['flow'].setValue(6)
        self.window.review_mode_buttons['beat'].click()
        self.window.review_mode_buttons['track'].click()
        self.window.review_mode_buttons['combined'].click()
        self.assertEqual(self.window.combined_sliders['flow'].score(), 6)

    def test_without_text_reaches_66_and_restores_excluded_score(self):
        ident = self.ready()
        self.window.list.setCurrentRow(0)
        self.assertFalse(self.window.save_rating_btn.isEnabled())
        for key in ('beat', 'flow', 'vibe', 'mix'):
            self.window.criterion_sliders[key].setValue(6)
        self.assertEqual(self.window.rating_total.text(), '— / 66')
        self.window.text_rating_enabled.setChecked(False)
        self.assertEqual(self.window.rating_total.text(), '66 / 66')
        self.assertFalse(self.window.criterion_sliders['text'].isEnabled())
        self.window.save_rating()
        self.window.load_rating()
        self.assertFalse(self.window.text_rating_enabled.isChecked())
        self.assertEqual(self.window.store.get(ident)['rating'], 66)
        self.window.text_rating_enabled.setChecked(True)
        self.assertFalse(self.window.save_rating_btn.isEnabled())
        QTest.keyClick(self.window.criterion_sliders['text'], Qt.Key_Home)
        self.assertEqual(self.window.rating_total.text(), '55 / 66')
        self.window.refresh()
        self.assertEqual(self.window.criterion_sliders['text'].value(), 1)

    def test_legacy_rating_is_shown_without_invented_criteria(self):
        ident = self.ready()
        self.window.store.rate(ident, 9, 'старый отзыв')
        self.window.refresh()
        self.window.list.setCurrentRow(0)
        self.assertIn('9/10', self.window.rating_hint.text())
        self.assertTrue(all(slider.score() is None for slider in self.window.criterion_sliders.values()))
        self.assertFalse(self.window.save_rating_btn.isEnabled())
        self.assertIn('Средний балл: 59.89/66', self.window.profiles.item(0).text())
        self.assertEqual(self.window.comment.text(), 'старый отзыв')

    def test_remove_selected_retains_review(self):
        ident = self.ready()
        self.window.store.rate(ident, 7, 'оставить в профиле')
        self.window.refresh()
        self.window.list.setCurrentRow(0)
        self.window.skip_selected()
        row = self.window.store.get(ident)
        self.assertEqual((row['status'], row['rating']), ('Пропущено', 7))
        self.assertEqual(self.window.store.profiles()[0]['average'], 7)

    def test_volume_and_progress(self):
        self.window.volume.setValue(35)
        self.assertAlmostEqual(self.window.audio.volume(), .35, places=5)
        self.assertEqual(module.load_config(module.APP)['volume'], 35)
        self.window.duration_changed(125000)
        self.window.position_changed(61000)
        self.assertEqual(self.window.duration.text(), '2:05')
        self.assertEqual(self.window.elapsed.text(), '1:01')
        self.assertEqual(self.window.seek.value(), 61000)

    def test_reward_selection_saved_and_old_socket_ignored(self):
        old = self.window.make_client('id')
        self.window.client = old
        self.window.cfg['reward_id'] = 'second'
        self.window.show_rewards([
            dict(id='first', title='Первая', is_enabled=True, is_user_input_required=True),
            dict(id='second', title='Музыка', is_enabled=True, is_user_input_required=True),
            dict(id='ignored', title='Без текста', is_enabled=True, is_user_input_required=False)])
        self.assertEqual(self.window.rewards.currentIndex(), 1)
        self.assertEqual(self.window.client.connected, 'second')
        self.assertTrue(old.closed)
        self.assertEqual(module.load_config(module.APP)['reward_id'], 'second')
        old.emit('connection', 'STALE')
        self.application.processEvents()
        self.assertNotEqual(self.window.status.text(), 'STALE')
        self.window.redeem(dict(id='bad', user_id='42', user_input='https://youtu.be/a', reward={'id': 'first'}))
        self.assertEqual(len(self.window.store.rows()), 0)
        self.window.redeem(dict(id='ok', user_id='42', user_name='Nick', user_input='https://youtu.be/a', reward={'id': 'second'}))
        self.assertEqual(self.window.store.profiles()[0]['viewer_key'], 'twitch:42')

    def test_multiple_rewards_restore_and_attach_independent_duration_limits(self):
        rewards = [dict(id=str(n), title=f'Трек до {n} минут', is_enabled=True, is_user_input_required=True) for n in (2,3,4)]
        self.window.client = self.window.make_client('id')
        self.window.cfg['reward_limits'] = {'2':120, '3':180, '4':240}
        self.window.show_rewards(rewards)
        self.assertEqual(self.window.client.connected, ['2','3','4'])
        self.assertEqual(self.window.rewards.currentText(), 'Принимаются награды: 3')
        self.assertEqual(module.load_config(module.APP)['reward_limits'], {'2':120,'3':180,'4':240})
        for n in (2,3,4):
            self.window.redeem(dict(id=f'redemption-{n}', user_name='Viewer', user_id='42',
                user_input='https://youtu.be/test', reward={'id':str(n),'title':f'До {n} мин'}))
        self.assertEqual([r['max_duration'] for r in self.window.store.rows()], [120,180,240])
        self.assertEqual(len(self.window.down.submitted), 3)
        self.window.redeem(dict(id='ignore', user_input='https://youtu.be/test', reward={'id':'other'}))
        self.assertEqual(len(self.window.store.rows()), 3)
        # Opening/saving the available rewards again restores all three.
        self.window.show_rewards(rewards)
        self.assertEqual(self.window.client.connected, ['2','3','4'])

    def test_priority_checkbox_persists_by_reward_id_and_affects_only_new_redemptions(self):
        self.window.client = self.window.make_client('id')
        self.window.cfg['reward_limits'] = {'normal': 120, 'priority': 157}
        rewards = [dict(id=key, title=key, is_enabled=True, is_user_input_required=True)
                   for key in ('normal', 'priority')]
        self.window.sync_reward_catalog(rewards)
        client = self.window.client

        def redeem(ident, reward):
            event = dict(id=ident, user_id='42', user_name='Viewer', user_input='https://youtu.be/test',
                         reward=dict(id=reward, title='Заказ трека'))
            self.window.redeem(event)
            return self.window.store.get_redemption(ident)

        def set_priority(dialog, enabled):
            dialog.priority_checks['priority'].setChecked(enabled)
            return QDialog.Accepted

        ordinary = redeem('ordinary', 'normal')
        earlier = redeem('earlier', 'priority')
        with patch.object(module.RewardDialog, 'exec', lambda dialog: set_priority(dialog, True)):
            self.window.configure_rewards()
        self.assertIs(self.window.client, client)
        self.window.cfg = module.load_config(module.APP)
        self.assertEqual(self.window.cfg['priority_reward_ids'], ['priority'])
        self.assertEqual(self.window.cfg['reward_limits'], {'normal': 120, 'priority': 157})

        self.window.sync_reward_catalog([rewards[0], dict(rewards[1], title='Переименованный заказ')])
        marked = redeem('marked', 'priority')
        redeem('marked', 'priority')
        self.assertEqual(marked['reward_priority'], 1)
        self.assertEqual(marked['max_duration'], 157)
        self.assertEqual([r['id'] for r in self.window.store.rows('active')],
                         [marked['id'], ordinary['id'], earlier['id']])

        def remove_priority(dialog):
            self.assertTrue(dialog.priority_checks['priority'].isChecked())
            return set_priority(dialog, False)

        with patch.object(module.RewardDialog, 'exec', remove_priority):
            self.window.configure_rewards()
        self.assertEqual(module.load_config(module.APP)['priority_reward_ids'], [])
        self.assertEqual(redeem('after', 'priority')['reward_priority'], 0)
        self.assertEqual(self.window.store.rows('active')[0]['id'], marked['id'])

    def test_priority_twitch_album_enters_queue_as_one_request(self):
        from test_albums import album_metadata
        ordinary = self.ready('ordinary')
        self.window.cfg['priority_reward_ids'] = ['album-reward']
        self.window.active_reward_limits = {'album-reward': 5400}
        event = dict(id='priority-album', user_name='viewer', user_id='123',
                     user_input='https://music.yandex.ru/album/123', reward=dict(id='album-reward', title='Альбом'))
        with patch.object(module, 'catalog', return_value=album_metadata()), \
                patch.object(self.window.order_notifications, 'notify') as notify:
            self.window.redeem(event)
            self.window.redeem(event)
            deadline = time.monotonic() + 4
            while self.window.jobs and time.monotonic() < deadline:
                self.application.processEvents()
        notify.assert_called_once()
        parent = self.window.store.get_redemption('priority-album')
        self.assertEqual(parent['reward_priority'], 1)
        self.assertEqual([r['id'] for r in self.window.store.rows('active')], [parent['id'], ordinary])
        self.assertEqual(len(self.window.store.album_tracks(parent['album_id'])), 2)

    def test_seconds_in_reward_limit_survive_settings_and_reach_request(self):
        self.window.client=self.window.make_client('id')
        self.window.cfg['reward_limits']={'music':157}
        self.window.show_rewards([dict(id='music',title='Заказ музыки',is_enabled=True,is_user_input_required=True)])
        self.assertEqual(module.load_config(module.APP)['reward_limits'],{'music':157})
        self.assertIn('2 мин 37 сек',self.window.rewards.toolTip())
        self.window.redeem(dict(id='exact-limit',user_name='Viewer',user_id='42',user_input='https://youtu.be/test',reward={'id':'music'}))
        self.assertEqual(self.window.store.rows()[0]['max_duration'],157)

    def test_refresh_applies_renamed_reward_limit_without_reconnecting(self):
        self.window.client = self.window.make_client('id')
        reward = dict(id='music', title='Трек до 5 минут', is_enabled=True, is_user_input_required=True)
        self.window.sync_reward_catalog([reward])
        socket_client = self.window.client
        self.window.handle_event('connection', 'Подключено · заявки принимаются')
        updated = dict(reward, title='Трек до 15 минут')
        socket_client.rewards = Mock(return_value=[updated])
        with patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed: done(fn())):
            self.window.reward_refresh_timer.timeout.emit()
        self.assertIs(self.window.client, socket_client)
        self.assertEqual(self.window.rewards.currentText(), updated['title'])
        self.assertEqual(self.window.telegram_reward_options, (('music', 900, updated['title']),))
        self.window.redeem(dict(id='after-refresh', user_name='Viewer', user_id='42',
            user_input='https://youtu.be/test', reward={'id': 'music'}))
        self.assertEqual(self.window.store.rows()[0]['max_duration'], 900)
        self.assertEqual(module.load_config(module.APP)['reward_limits'], {'music': 900})

    def test_changed_reward_limit_reaches_existing_album_and_retry(self):
        from test_albums import album_metadata
        from media import metadata_filter
        self.window.client=self.window.make_client('id')
        reward=dict(id='album',title='Альбом',is_enabled=True,is_user_input_required=True)
        self.window.cfg['reward_limits']={'album':900}
        self.window.show_rewards([reward])
        album, ids=self.window.store.add_album(album_metadata(),Path(self.folder.name)/'album',
            redemption='old-redemption',max_duration=900,reward_title='Альбом',reward_id='album')
        self.window.store.update(ids[0],duration=3600,status='Ошибка Яндекса',error='Лимит 15 минут')
        self.window.cfg['reward_limits']={'album':5400}
        self.window.show_rewards([reward])
        self.window.retry_album(album)
        self.assertEqual(self.window.store.album_request(album)['max_duration'],5400)
        row=self.window.store.get(ids[0])
        self.assertEqual(row['max_duration'],5400)
        self.assertEqual(row['error'],'')
        self.assertIn(ids[0],self.window.down.submitted)
        self.assertIsNone(metadata_filter({'duration':3600},max_seconds=row['max_duration']))

    def test_manual_refresh_adopts_title_and_disabled_reward_is_not_accepted(self):
        self.window.client = self.window.make_client('id')
        self.window.cfg['reward_limits'] = {'music': 157}
        reward = dict(id='music', title='Трек до 5 минут', is_enabled=True, is_user_input_required=True)
        self.window.sync_reward_catalog([reward])
        self.assertEqual(self.window.active_reward_limits, {'music': 157})
        self.window.sync_reward_catalog([reward], manual=True)
        self.assertEqual(self.window.active_reward_limits, {'music': 300})
        self.window.sync_reward_catalog([dict(reward, is_enabled=False)])
        self.window.redeem(dict(id='disabled', user_input='https://youtu.be/test', reward={'id': 'music'}))
        self.assertEqual(self.window.store.rows(), [])
        self.window.sync_reward_catalog([reward])
        self.assertEqual(self.window.active_reward_limits, {'music': 300})

    def test_worker_callbacks_run_on_gui_thread(self):
        results = []
        self.window.run_async(lambda: QThread.currentThread(),
                              lambda worker_thread: results.append((worker_thread, QThread.currentThread())))
        deadline = time.monotonic() + 3
        while (self.window.jobs or not results) and time.monotonic() < deadline:
            self.application.processEvents()
        self.assertEqual(len(results), 1)
        self.assertIs(results[0][1], self.application.thread())
        self.assertIsNot(results[0][0], self.application.thread())
        self.assertFalse(self.window.jobs)

    def test_close_waits_for_worker_without_destroying_running_thread(self):
        release = Event()
        self.window.run_async(lambda: release.wait(2), lambda _: self.fail('Callback after closing'))
        self.window.close()
        self.assertTrue(self.window.closing)
        release.set()
        deadline = time.monotonic() + 3
        while self.window.jobs and time.monotonic() < deadline:
            self.application.processEvents()
        self.assertFalse(self.window.jobs)

    @patch.object(module, 'TELEGRAM_PAUSED', False)
    def test_telegram_redemption_is_not_sent_to_url_downloader(self):
        self.window.redeem(dict(id='tg-order', user_id='42', user_name='viewer', user_input='в тг'))
        rows = self.window.store.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['source'], 'Telegram')
        self.assertEqual(rows[0]['status'], 'Ожидает Telegram')
        self.assertEqual(self.window.down.submitted, [])
        self.assertEqual(self.window.telegram_pending.count(), 1)

    @patch.object(module, 'TELEGRAM_PAUSED', False)
    def test_telegram_manual_assignment_uses_twitch_profile(self):
        self.window.telegram = SimpleNamespace(chat_id='-1001', bot_id='12345')
        file = self.window.telegram_inbox.remember('12345', '-1001', {
            'message_id': 1, 'date': time.time(), 'from': {'id': 900, 'username': 'different_tg_nick'},
            'audio': {'file_id': 'f', 'file_name': 'song.mp3', 'file_size': 500}})
        self.window.redeem(dict(id='tg-order', user_id='42', user_name='twitch_nick', user_input='в тг'))
        self.window.telegram_files.setCurrentRow(0)
        self.window.telegram_pending.setCurrentIndex(0)
        self.window.assign_telegram()
        row = self.window.store.rows()[0]
        self.assertEqual(row['status'], 'Ожидает загрузки')
        self.assertEqual(row['telegram_code'], file['code'])
        self.assertEqual(row['viewer'], 'twitch_nick')
        self.assertEqual(self.window.store.profiles()[0]['viewer_key'], 'twitch:42')

    def test_telegram_settings_dialog_opens_without_network(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QDialog
        def cancel():
            for widget in self.application.topLevelWidgets():
                if isinstance(widget, QDialog):
                    widget.reject()
        QTimer.singleShot(20, cancel)
        with patch('app.keyring.get_password', return_value=None), patch('telegram_support.requests.post') as network:
            self.window.configure_telegram()
        network.assert_not_called()

    def test_telegram_proxy_saved_and_used_at_next_start(self):
        self.window.cfg['client_id'] = 'client'
        with patch('app.QInputDialog.getText', return_value=('socks5://127.0.0.1:1080', True)):
            self.window.configure_telegram_proxy()
        saved = module.load_config(Path(self.folder.name))
        self.assertEqual(saved['telegram_proxy'], 'socks5h://127.0.0.1:1080')
        with patch('app.TelegramOrders') as bot:
            bot.return_value.thread = None
            self.window.start_private_bot('12345:test')
        self.assertEqual(bot.call_args.kwargs['proxy'], saved['telegram_proxy'])

    def test_telegram_is_paused_hidden_and_never_autoconnects(self):
        self.assertTrue(module.TELEGRAM_PAUSED)
        self.assertFalse(self.window.tabs.isTabVisible(5))
        self.window.cfg.update(telegram_enabled=True, telegram_chat='-1001')
        with patch('app.keyring.get_password') as credentials:
            self.window.telegram_if_ready()
        credentials.assert_not_called()
        with self.assertRaises(ValueError):
            self.window.add_request('в тг', 'viewer')
        self.assertEqual(self.window.store.rows(), [])

    def test_twitch_telegram_notes_are_skipped_without_queue_profile_or_download(self):
        for n,text in enumerate(('в тг','скинул в тг','В Т.Г.!','в телеграмме TT-BAD',
                                 'https://youtu.be/example трек в тг')):
            self.window.redeem(dict(id=f'skip-{n}',user_id='42',user_name='Viewer',user_input=text))
        self.assertEqual(self.window.store.rows(), [])
        self.assertEqual(self.window.store.profiles(), [])
        self.assertEqual(self.window.down.submitted, [])
        self.assertIn('пропущена — трек в Telegram', self.window.log.toPlainText())
        self.assertNotIn('Заявка отклонена', self.window.log.toPlainText())
        self.window.redeem(dict(id='ordinary',user_id='42',user_name='Viewer',user_input='https://youtu.be/example'))
        self.assertEqual(len(self.window.store.rows()), 1)
        self.assertEqual(len(self.window.down.submitted), 1)

    def test_player_cover_changes_with_track_and_resets_to_app_icon(self):
        from PySide6.QtGui import QImage,QColor
        ident=self.ready('Viewer')
        path=module.APP/'cover.png'
        image=QImage(64,64,QImage.Format_RGB32)
        image.fill(QColor('#c6f52b'))
        image.save(str(path))
        self.window.store.update(ident,cover_path=str(path))
        self.window.play_row(self.window.store.get(ident))
        self.assertFalse(self.window.cover_badge.pixmap().isNull())
        self.assertEqual(self.window.cover_badge.pixmap().toImage().pixelColor(20,20).name(),'#c6f52b')
        self.window.clear_current()
        self.assertEqual(self.window.cover_badge.toolTip(),'TwitchTune')
        self.assertFalse(self.window.cover_badge.pixmap().isNull())

    def test_player_stays_at_bottom_and_transport_is_centered(self):
        for width, height in ((1280, 800), (1040, 700)):
            self.window.resize(width, height)
            self.window.show()
            self.application.processEvents()
            center = self.window.play.mapTo(self.window, self.window.play.rect().center())
            self.assertLess(abs(center.x() - self.window.width()/2), 3)
            self.assertGreater(self.window.player_dock.geometry().bottom(), self.window.height()-22)
            self.assertEqual(self.window.player_dock.height(), 112)

    def test_transport_artwork_follows_playback_state(self):
        self.window.playback_changed(QMediaPlayer.PlayingState)
        self.assertTrue(self.window.play.playing)
        self.assertTrue(self.window.deck.timer.isActive())
        self.window.playback_changed(QMediaPlayer.PausedState)
        self.assertFalse(self.window.play.playing)
        self.assertFalse(self.window.deck.timer.isActive())

    def test_album_twitch_completion_waits_for_last_track(self):
        from test_albums import album_metadata
        album, ids=self.window.store.add_album(album_metadata(),Path(self.folder.name)/'album',
                                               redemption='album-request',reward_id='reward')
        parent=self.window.store.album_request(album)
        self.window.twitch_completions.bind(dict(id='album-request',reward={'id':'reward'},broadcaster_user_id='channel'),'app')
        self.window.current=parent['id']; self.window.album_track_index=0
        with patch.object(self.window,'play_album_at') as next_track:
            self.window.media_status(QMediaPlayer.EndOfMedia)
            next_track.assert_called_once_with(album,1)
        state=lambda:self.window.store.db.execute("SELECT state FROM twitch_completions WHERE redemption='album-request'").fetchone()[0]
        self.assertEqual(state(),'waiting')
        self.window.album_track_index=1
        self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertEqual(state(),'awaiting_rating')

    def test_playing_selected_album_track_uses_parent_order_and_completion(self):
        from test_albums import album_metadata
        album, ids=self.window.store.add_album(album_metadata(),Path(self.folder.name)/'album',
                                               redemption='album-request',reward_id='reward')
        parent=self.window.store.album_request(album)
        self.window.twitch_completions.bind(dict(id='album-request',reward={'id':'reward'},broadcaster_user_id='channel'),'app')
        for ident in ids:
            path=Path(self.folder.name)/(ident+'.mp3'); path.write_bytes(b'audio')
            self.window.store.update(ident,status='Готово',path=str(path))
        self.window.review_track(ids[1])
        self.window.comment.setText('draft for this track')
        self.window.criterion_sliders['text'].restore_score(5)
        self.window.toggle()
        self.assertEqual(self.window.current,parent['id'])
        self.assertEqual(self.window.album_track_index,1)
        self.assertEqual(self.window.store.get(parent['id'])['status'],'Играет')
        self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertEqual(self.window.store.get(ids[1])['status'],'Готово')
        self.assertEqual(self.window.store.get(parent['id'])['status'],'Ждёт оценки')
        self.assertEqual(self.window.review_id,ids[1])
        self.assertEqual(self.window.comment.text(),'draft for this track')
        self.assertEqual(self.window.criterion_sliders['text'].score(),5)
        state=self.window.store.db.execute("SELECT state FROM twitch_completions WHERE redemption='album-request'").fetchone()[0]
        self.assertEqual(state,'awaiting_rating')
        self.window.review_album(album)
        self.assertEqual(self.window.review_id,parent['id'])

    def test_natural_end_waits_for_rating_and_skip_does_not_fulfill(self):
        ident=self.ready()
        self.window.store.db.execute("UPDATE queue SET redemption='request',reward_id='reward' WHERE id=?",(ident,))
        self.window.store.db.commit()
        self.window.twitch_completions.bind(dict(id='request',reward={'id':'reward'},broadcaster_user_id='channel'),'app')
        self.window.play_row(self.window.store.get(ident))
        self.window.media_status(QMediaPlayer.EndOfMedia)
        state=self.window.store.db.execute("SELECT state FROM twitch_completions WHERE redemption='request'").fetchone()[0]
        self.assertEqual(state,'awaiting_rating')
        self.assertEqual(self.window.store.get(ident)['status'],'Ждёт оценки')
        self.assertIsNone(self.window.current)
        other=self.ready()
        self.window.store.db.execute("UPDATE queue SET redemption='skipped',reward_id='reward' WHERE id=?",(other,))
        self.window.store.db.commit()
        self.window.twitch_completions.bind(dict(id='skipped',reward={'id':'reward'},broadcaster_user_id='channel'),'app')
        self.window.play_row(self.window.store.get(other))
        self.window.skip_current()
        self.assertEqual(self.window.store.db.execute("SELECT state FROM twitch_completions WHERE redemption='skipped'").fetchone()[0],'waiting')

    def test_settings_palettes_apply_without_interrupting_playback(self):
        from theme import THEMES
        ident = self.ready()
        with patch.object(self.window, 'start_lyrics_lookup'), patch.object(self.window, 'ensure_cover'):
            self.window.play_row(self.window.store.get(ident))
        self.window.volume.setValue(37)
        self.window.nav_buttons[3].click()
        self.assertEqual(self.window.tabs.currentIndex(), 3)
        self.assertTrue(self.window.tabs.isTabVisible(3))
        for key, theme in THEMES.items():
            self.window.theme_buttons[key].click()
            self.assertEqual(self.window.theme_key, key)
            self.assertEqual(module.load_config(module.APP)['theme'], key)
            self.assertEqual(module.load_config(module.APP)['volume'], 37)
            self.assertEqual(self.window.current, ident)
            self.assertEqual(self.window.player.playbackState(), QMediaPlayer.PlayingState)
            self.assertEqual(self.window.deck.ink('#c6f52b').name(), theme['accent'])
            self.assertEqual(self.window.play.ink('#c6f52b').name(), theme['accent'])
            self.assertEqual(sum(button.isChecked() for button in self.window.theme_buttons.values()), 1)

    def test_biohazard_all_palettes_preserve_playback_and_restore_style(self):
        from theme import THEMES, bio_image
        from PySide6.QtGui import QPixmap
        ident = self.ready()
        self.window.play_row(self.window.store.get(ident))
        self.window.interface_style_picker.setCurrentIndex(
            self.window.interface_style_picker.findData('biohazard'))
        self.window.show()
        for key, theme in THEMES.items():
            self.window.apply_theme(key)
            self.application.processEvents()
            self.assertEqual(self.window.play.ink('#c6f52b').name(), theme['accent'])
            self.assertEqual(self.window.current, ident)
            self.assertEqual(self.window.player.playbackState(), QMediaPlayer.PlayingState)
            self.assertFalse(self.window.palette_options.isHidden())
            self.assertFalse(self.window.bio_speaker_left.isHidden())
            self.assertFalse(self.window.grab().isNull())
            for kind in ('panel', 'button'):
                self.assertFalse(QPixmap(bio_image(kind, key)).isNull())
        self.assertEqual(module.load_config(module.APP)['interface_style'], 'biohazard')
        other = module.Main()
        try:
            self.assertEqual(other.interface_style, 'biohazard')
            self.assertEqual(other.theme_key, key)
        finally:
            other.close()
            other.store.db.close()
            other.deleteLater()
        self.window.interface_style_picker.setCurrentIndex(
            self.window.interface_style_picker.findData('classic'))
        self.assertTrue(self.window.bio_speaker_left.isHidden())
        self.assertEqual(self.window.play.ink('#c6f52b').name(), THEMES[key]['accent'])

    def test_saved_theme_restores_and_does_not_change_other_windows(self):
        module.save_config(module.APP, {'theme': 'violet', 'volume': 44})
        other = module.Main()
        try:
            self.assertEqual(other.theme_key, 'violet')
            self.assertTrue(other.theme_buttons['violet'].isChecked())
            self.assertEqual(other.volume.value(), 44)
            self.assertEqual(self.window.theme_key, 'green')
            self.assertNotEqual(other.play.ink('#c6f52b'), self.window.play.ink('#c6f52b'))
        finally:
            other.close()
            other.store.db.close()
            other.deleteLater()
            self.application.processEvents()

    def test_unknown_theme_falls_back_to_readable_default(self):
        for invalid in ('unknown', None, ['red']):
            self.window.apply_theme(invalid)
            self.assertEqual(self.window.theme_key, 'green')
            self.assertTrue(self.window.theme_buttons['green'].isChecked())

    def test_finished_song_leaves_queue_and_keeps_review_draft(self):
        first, second = self.ready('a'), self.ready('b')
        self.window.list.setCurrentRow(0)
        for slider in self.window.criterion_sliders.values(): slider.setValue(4)
        self.window.comment.setText('Отзыв после прослушивания')
        self.window.next_track()
        self.window.media_status(QMediaPlayer.EndOfMedia)
        self.assertIsNone(self.window.current)
        self.assertEqual(self.window.store.get(second)['status'],'Готово')
        self.assertEqual(self.window.list.count(), 2)
        self.assertEqual(self.window.store.get(first)['status'], 'Ждёт оценки')
        self.assertEqual(self.window.history_list.count(), 0)
        self.assertEqual(self.window.selected()['id'], first)
        self.assertEqual(self.window.comment.text(), 'Отзыв после прослушивания')
        self.window.save_rating()
        self.assertEqual(self.window.store.get(first)['rating'], 44)
        self.assertEqual(self.window.history_list.count(), 1)
        self.assertEqual(self.window.history_list.item(0).data(Qt.UserRole)['id'], first)
        self.assertEqual(self.window.queue_count.text(), '01')

    def test_history_review_and_profile_open_archived_track(self):
        ident = self.ready('viewer')
        self.window.store.update(ident, status='Прослушано')
        self.window.refresh()
        self.assertEqual(self.window.list.count(), 0)
        self.window.tabs.setCurrentIndex(2)
        self.window.history_list.setCurrentRow(0)
        for slider in self.window.criterion_sliders.values(): slider.setValue(6)
        self.window.comment.setText('Комментарий в истории')
        self.window.save_rating()
        self.assertEqual(self.window.store.get(ident)['comment'], 'Комментарий в истории')
        self.assertEqual(self.window.store.profiles()[0]['average66'], 66)
        self.window.select_history_track(self.window.profile_history.item(0))
        self.assertEqual(self.window.tabs.currentIndex(), 2)
        self.assertEqual(self.window.selected()['id'], ident)
        self.assertEqual(self.window.criterion_sliders['text'].value(), 6)

    def test_history_top_ranks_both_rating_scales_and_searches_titles(self):
        from test_albums import album_metadata

        def finished(title, **metadata):
            ident = self.ready()
            self.window.store.update(ident, title=title, status='Прослушано', **metadata)
            return ident

        current_max = finished('Северный ветер')
        self.window.store.rate_criteria(current_max, dict.fromkeys(self.window.criterion_sliders, 6))
        legacy_max = finished('Белый шум', track='Ветер с моря')
        self.window.store.rate(legacy_max, 10)
        legacy_nine = finished('Тихий ветер')
        self.window.store.rate(legacy_nine, 9)
        current_lower = finished('Летний ветер')
        self.window.store.rate_criteria(current_lower, dict.fromkeys(self.window.criterion_sliders, 5))
        unrated = finished('Ветер без оценки')
        album, _ = self.window.store.add_album(album_metadata(), Path(self.folder.name) / 'album')
        album_row = self.window.store.album_request(album)
        self.window.store.rate(album_row['id'], 10)
        self.window.store.finish(album_row['id'])
        self.ready()
        self.window.refresh()
        self.window.tabs.setCurrentIndex(2)

        def shown():
            widget = self.window.history_list
            return [widget.item(i).data(Qt.UserRole)['id'] for i in range(widget.count())]

        recent = [row['id'] for row in self.window.store.rows('history')]
        self.assertEqual(shown(), recent)
        self.assertIn(unrated, shown())
        self.assertIn(album_row['id'], shown())
        self.window.history_sort.setCurrentIndex(self.window.history_sort.findData('top'))
        self.assertEqual(shown(), [legacy_max, current_max, legacy_nine, current_lower])
        self.window.history_search.setText('  ВЕТЕР  ')
        self.assertEqual(shown(), [legacy_max, current_max, legacy_nine, current_lower])
        self.window.history_search.setText('МоРя')
        self.assertEqual(shown(), [legacy_max])
        self.assertEqual(self.window.queue_summary.text(), '01 ЗАЯВОК')
        self.assertEqual(self.window.list.count(), 1)
        self.window.history_search.setText('нет такого трека')
        self.assertEqual(shown(), [])
        self.assertIn('ничего не найдено', self.window.history_empty.text())
        self.window.history_search.clear()
        self.window.history_sort.setCurrentIndex(0)
        self.assertEqual(shown(), recent)

    def test_history_filters_preserve_visible_review_and_can_open_hidden_profile_track(self):
        ident = self.ready('viewer')
        self.window.store.update(ident, title='Midnight Session', status='Прослушано')
        self.window.store.rate(ident, 9)
        self.window.refresh()
        self.window.tabs.setCurrentIndex(2)
        self.window.history_list.setCurrentRow(0)
        self.window.comment.setText('Черновик оценки')
        self.window.history_search.setText('midnight')
        self.window.history_sort.setCurrentIndex(1)
        self.assertEqual(self.window.selected()['id'], ident)
        self.assertEqual(self.window.comment.text(), 'Черновик оценки')
        self.window.history_search.setText('другой трек')
        self.assertIsNone(self.window.selected())
        self.assertEqual(self.window.history_list.count(), 0)
        self.window.select_track(ident)
        self.assertEqual(self.window.history_search.text(), '')
        self.assertEqual(self.window.history_sort.currentData(), 'top')
        self.assertEqual(self.window.history_list.currentItem().data(Qt.UserRole)['id'], ident)

    def test_skipped_track_can_return_to_queue_without_duplicate_profile(self):
        ident = self.ready('viewer')
        self.window.list.setCurrentRow(0)
        self.window.store.rate(ident, 7, 'сохранить')
        self.window.skip_selected()
        self.assertEqual(self.window.list.count(), 0)
        self.assertEqual(self.window.history_list.count(), 1)
        self.window.tabs.setCurrentIndex(2)
        self.window.history_list.setCurrentRow(0)
        self.window.restore_history()
        self.assertEqual(self.window.tabs.currentIndex(), 0)
        self.assertEqual(self.window.history_list.count(), 0)
        self.assertEqual(self.window.list.count(), 1)
        self.assertEqual(self.window.store.get(ident)['status'], 'Готово')
        self.assertEqual(self.window.store.get(ident)['rating'], 7)
        self.assertEqual(self.window.store.profiles()[0]['total'], 1)

    def test_lyrics_popup_is_nonmodal_and_preserves_playback(self):
        ident = self.ready('viewer')
        self.window.store.update(ident, title='Test Artist — Test Song', artist='Test Artist', track='Test Song')
        self.window.play_row(self.window.store.get(ident))
        record = dict(id=1, artistName='Test Artist', trackName='Test Song', duration=120,
                      plainLyrics='Тестовая строка\nЭто текст для проверки интерфейса.', instrumental=False)
        self.window.lyrics_candidates = [record]
        self.window.show_lyrics()
        dialog = self.window.lyrics_window
        self.assertEqual(dialog.windowModality(), Qt.NonModal)
        self.assertEqual(dialog.body.toPlainText(), record['plainLyrics'])
        self.assertEqual(self.window.current, ident)
        self.assertEqual(self.window.player.playbackState(), QMediaPlayer.PlayingState)
        self.window.show_lyrics()
        self.assertIs(self.window.lyrics_window, dialog)
        dialog.reject()
        self.assertIsNone(self.window.lyrics_window)

    def test_soundcloud_lyrics_search_ignores_saved_description(self):
        ident = self.window.store.add('https://soundcloud.com/artist/track', 'Viewer')
        self.window.store.update(ident, title='Artist — Song', description_checked=2,
                                 description_lyrics='Строка из описания', soundcloud_description='Описание трека')
        self.window.current = ident
        record = dict(artistName='Artist', trackName='Song', plainLyrics='Найденный текст', source='LRCLIB')
        with patch.object(self.window.lyrics_client, 'search', return_value=[record]) as external, \
                patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: done(fn())):
            self.window.start_lyrics_lookup(self.window.store.get(ident))
            external.assert_called_once()
        self.window.show_lyrics()
        dialog = self.window.lyrics_window
        self.assertEqual(dialog.body.toPlainText(), 'Найденный текст')
        self.assertIn('LRCLIB', dialog.source_label.text())
        dialog.reject()

    def test_cloud_settings_and_reader_use_saved_key_and_open_verified_page(self):
        from lyrics_window import LyricsDialog

        settings = self.window.lyrics_cloud_settings
        field = next(field for field in settings.findChildren(module.QLineEdit)
                     if field.accessibleName() == 'API-ключ Serper')
        self.assertEqual(field.echoMode(), module.QLineEdit.Password)
        field.setText('dummy-key-for-tests-only')
        with patch('lyrics_cloud.keyring.set_password') as setter:
            settings.update_key('serper', field)
        setter.assert_called_once_with('TwitchTune.LyricsSearch', 'serper', 'dummy-key-for-tests-only')
        self.assertFalse(field.text())
        self.assertNotIn('dummy-key-for-tests-only', (module.APP / 'settings.json').read_text(encoding='utf-8'))

        row = dict(id='test', title='Artist — Song', artist='Artist', track='Song', duration=60)
        result = dict(artistName='Artist', trackName='Song', linkOnly=True, source='Genius',
                      searchProvider='Serper', sourceUrl='https://genius.com/Artist-song-lyrics')
        client = Mock()
        client.search.return_value = [result]
        dialog = LyricsDialog(row, client, self.window, [])
        try:
            dialog.track.setText('https://youtu.be/ABCDEFGHIJK')
            with patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: done(fn())):
                dialog.cloud_search.click()
            self.assertEqual(client.search.call_args.args[1], 'https://youtu.be/ABCDEFGHIJK')
            self.assertTrue(client.search.call_args.kwargs['cloud_only'])
            dialog.versions.setCurrentIndex(0)
            self.assertIn('Serper', dialog.source_label.text())
            with patch('lyrics_window.QDesktopServices.openUrl') as open_url:
                dialog.open_source.click()
            self.assertEqual(open_url.call_args.args[0].toString(), result['sourceUrl'])
        finally:
            dialog.reject()

    def test_lyrics_refresh_failure_keeps_previous_text_visible(self):
        from lyrics import LyricsError
        ident=self.ready('viewer');self.window.current=ident
        self.window.lyrics_candidates=[dict(artistName='Artist',trackName='Song',plainLyrics='Собственный прежний текст',source='Genius',duration=0)]
        self.window.show_lyrics();dialog=self.window.lyrics_window
        dialog.versions.setCurrentIndex(0)
        before=dialog.body.toPlainText()
        self.assertEqual(before,'Собственный прежний текст')
        def run(fn,done,failed=None):
            try:done(fn())
            except Exception as error:failed(error)
        with patch.object(self.window.lyrics_resolver,'search',side_effect=LyricsError('Genius недоступен')),patch.object(self.window,'run_async',side_effect=run):
            dialog.search()
        self.assertEqual(dialog.body.toPlainText(),before)
        self.assertIn('предыдущий результат',dialog.info.text())
        dialog.reject()

    def test_soundcloud_without_description_lyrics_falls_back_to_lrclib(self):
        ident=self.window.store.add('https://soundcloud.com/artist/track','Viewer')
        self.window.store.update(ident,title='Artist — Song',description_checked=2)
        self.window.current=ident
        with patch.object(self.window.lyrics_client,'search',return_value=[]) as external, patch.object(self.window,'run_async',side_effect=lambda fn,done,failed=None:done(fn())):
            self.window.start_lyrics_lookup(self.window.store.get(ident))
        external.assert_called_once()
        self.assertEqual(external.call_args.args[:2],('Artist','Song'))

    def test_soundcloud_artist_is_kept_when_lyrics_result_has_no_artist(self):
        ident = self.window.store.add('https://soundcloud.com/artist/track')
        self.window.store.update(ident, title='Song', track='Song', artist='Artist Nick')
        self.window.current = ident
        self.window.lyrics_candidates = [dict(trackName='Song', artistName=None,
                                              plainLyrics='Строка текста', source='LRCLIB')]
        self.window.show_lyrics()
        dialog = self.window.lyrics_window
        dialog.versions.setCurrentIndex(0)
        self.assertEqual(dialog.body.toPlainText(), 'Строка текста')
        self.assertEqual(dialog.artist_label.text(), 'Artist Nick')
        dialog.reject()

    def test_legacy_soundcloud_artist_is_recovered_without_audio_download(self):
        url = 'https://api-v2.soundcloud.com/tracks/111'
        ident = self.window.store.add(url)
        self.window.store.update(ident, title='Song', track='Song', description_checked=2)
        self.window.current = ident
        self.window.lyrics_candidates = []
        with patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: done(fn())), \
                patch('media.extract_soundcloud', return_value={'uploader': 'Artist Nick'}) as extract:
            self.window.show_lyrics()
        self.assertEqual(extract.call_args.args[1], url)
        self.assertFalse(extract.call_args.kwargs['download'])
        self.assertEqual(self.window.store.get(ident)['artist'], 'Artist Nick')
        self.assertEqual(self.window.lyrics_window.artist_label.text(), 'Artist Nick')
        self.window.lyrics_window.reject()

    def test_soundcloud_profile_handle_is_visible_when_metadata_is_unavailable(self):
        ident = self.window.store.add('https://soundcloud.com/artist-nick/song')
        self.window.store.update(ident, title='Song', track='Song')
        self.window.current = ident
        self.window.lyrics_candidates = []
        with patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: done(fn())), \
                patch('media.extract_soundcloud', side_effect=RuntimeError('Service unavailable')):
            self.window.show_lyrics()
        self.assertEqual(self.window.lyrics_window.artist_label.text(), '@artist-nick')
        self.window.lyrics_window.reject()

    def test_soundcloud_description_opens_separately_and_refreshes_without_audio_download(self):
        ident = self.window.store.add('https://soundcloud.com/artist/track', 'Viewer')
        raw = 'Короткий текст\nhttps://example.org\n@artist'
        self.window.store.update(ident, title='Artist — Song', description_checked=2, soundcloud_description=raw)
        self.window.current = ident
        record = dict(artistName='Artist', trackName='Song', plainLyrics='Текст песни', source='LRCLIB')
        with patch.object(self.window.lyrics_client, 'search', return_value=[record]), \
                patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: done(fn())):
            self.window.start_lyrics_lookup(self.window.store.get(ident))
            self.assertFalse(self.window.description_button.isHidden())
            self.window.description_button.click()
            description = self.window.description_window
            self.assertEqual(description.body.toPlainText(), raw)
            self.assertEqual(description.artist_label.text(), 'Artist')
            self.window.show_lyrics()
            lyrics = self.window.lyrics_window
            lyrics.description_button.click()
            self.assertIs(self.window.description_window, description)
            with patch('media.extract_soundcloud', return_value={
                'description': 'Обновлённое описание', 'uploader': 'Artist Nick',
            }) as extract:
                description.refresh_button.click()
                self.assertFalse(extract.call_args.kwargs['download'])
                self.assertEqual(description.body.toPlainText(), 'Обновлённое описание')
                self.assertEqual(description.artist_label.text(), 'Artist Nick')
            self.assertEqual(lyrics.body.toPlainText(), 'Текст песни')
            description.reject()
            lyrics.reject()
            self.assertIsNone(self.window.description_window)

    def test_lyrics_fallback_is_connected_to_main_and_reader_with_source_label(self):
        from lyrics import LyricsError
        ident=self.ready()
        self.window.store.update(ident,title='Artist — Song')
        self.window.current=ident
        record=dict(trackName='Song',artistName='Artist',plainLyrics='Собственная строка',source='Genius',sourceUrl='https://genius.com/test-lyrics')
        with patch.object(self.window.lyrics_client,'search',side_effect=LyricsError('busy')), patch.object(self.window.lyrics_resolver.genius,'search',return_value=[record]) as genius, patch.object(self.window,'run_async',side_effect=lambda fn,done,failed=None:done(fn())):
            self.window.start_lyrics_lookup(self.window.store.get(ident))
            self.window.show_lyrics()
            dialog=self.window.lyrics_window
            self.assertEqual(dialog.body.toPlainText(),record['plainLyrics'])
            self.assertEqual(dialog.source_label.text(),'Источник текста: Genius')
            dialog.search()
            self.assertEqual(genius.call_count,2)
            self.assertIn('Genius',dialog.source_label.text())
        dialog.reject()

    def test_yandex_lyrics_reader_uses_exact_source_id_even_without_artist(self):
        from lyrics_window import LyricsDialog
        row=dict(id='reader',title='Song',source='Яндекс Музыка')
        record=dict(trackName='Song',artistName='',plainLyrics='Собственная строка',source='Яндекс Музыка')
        dialog=LyricsDialog(row,FakeLyrics(),self.window,[record])
        self.assertEqual(dialog.body.toPlainText(),record['plainLyrics'])
        self.assertEqual(dialog.source_label.text(),'Источник текста: Яндекс Музыка')
        dialog.reject()

    def test_lyrics_reader_cleans_plain_timestamps_and_offers_font_controls(self):
        from lyrics_window import LyricsDialog
        row = dict(id='reader', title='Artist — Song', artist='Artist', track='Song', duration=120)
        record = dict(artistName='Artist', trackName='Song', duration=120,
                      plainLyrics='[00:01.20]Первая строка\n[00:02.30]Вторая строка')
        dialog = LyricsDialog(row, FakeLyrics(), self.window, [record])
        self.assertEqual(dialog.body.toPlainText(), 'Первая строка\nВторая строка')
        self.assertEqual(dialog.body.document().firstBlock().blockFormat().lineHeight(), 150)
        self.assertTrue(dialog.versions.isHidden())
        self.assertTrue(dialog.search_panel.isHidden())
        dialog.resize_text(1)
        self.assertEqual(dialog.body.font().pointSize(), 16)
        dialog.show_results([dict(record, artistName='Other artist')])
        self.assertFalse(dialog.versions.isHidden())
        self.assertFalse(dialog.search_panel.isHidden())
        dialog.versions.setCurrentIndex(0)
        self.assertIn('Первая строка', dialog.body.toPlainText())
        dialog.reject()

    def test_vk_settings_profile_check_disconnect_and_error_shortcut(self):
        settings=self.window.vk_settings
        settings.source.setCurrentIndex(settings.source.findData('firefox'))
        settings.set_profile('dummy-profile')
        self.assertEqual(module.load_config(module.APP)['vk_profiles']['firefox'],'dummy-profile')
        with patch('vk_settings.check_vk_session',return_value='Вход VK подтверждён') as check, patch.object(self.window,'run_async',side_effect=lambda fn,done,failed=None:done(fn())):
            settings.check_session()
            self.assertIn('подтверждён',settings.info.text())
            self.assertEqual(check.call_args.args[0]['vk_auth'],'firefox')
        ident=self.window.store.add('https://vk.ru/audio1_2','Viewer')
        self.window.store.update(ident,status='Нужна замена',error='Нужен вход VK')
        self.window.refresh();self.window.list.setCurrentRow(0)
        self.assertFalse(self.window.vk_settings_button.isHidden())
        self.window.vk_settings_button.click()
        self.assertEqual(self.window.tabs.currentIndex(),3)
        self.assertTrue(self.window.settings_sections['music'][0].isChecked())
        settings.disconnect()
        self.assertEqual(module.load_config(module.APP)['vk_auth'],'')
        self.assertFalse(settings.check.isEnabled())

    def test_yandex_download_error_is_visible_and_opens_settings(self):
        ident = self.window.store.add('https://music.yandex.ru/track/155671332')
        self.window.store.update(ident, status='Ошибка Яндекса', error='Вход Яндекса не найден')
        self.window.refresh()
        self.window.list.setCurrentRow(0)
        self.assertFalse(self.window.download_error_box.isHidden())
        self.assertIn('Вход Яндекса не найден', self.window.download_error.text())
        self.window.yandex_settings_button.click()
        self.assertEqual(self.window.tabs.currentIndex(), 3)
        self.assertTrue(self.window.settings_sections['music'][0].isChecked())
        self.window.store.update(ident, error='', status='Ожидает загрузки')
        self.window.refresh()
        self.assertTrue(self.window.download_error_box.isHidden())

    def test_stale_lyrics_result_cannot_replace_next_track(self):
        first, second = self.ready('a'), self.ready('b')
        calls = []
        with patch.object(self.window, 'ensure_cover'), patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: calls.append((done, failed))):
            self.window.play_row(self.window.store.get(first))
            self.window.play_row(self.window.store.get(second))
        calls[0][0]([dict(trackName='wrong song')])
        self.assertIsNone(self.window.lyrics_candidates)
        calls[1][0]([])
        self.assertEqual(self.window.lyrics_candidates, [])
        self.assertEqual(self.window.lyrics_button.text(), 'Найти текст')
        self.assertEqual(self.window.current, second)

    def test_lyrics_popup_can_close_while_request_is_running(self):
        ident = self.ready('viewer')
        with patch.object(self.window, 'start_lyrics_lookup'):
            self.window.play_row(self.window.store.get(ident))
        release = Event()
        self.window.lyrics_client.search = lambda *args, **kwargs: (release.wait(2) and []) or []
        self.window.lyrics_candidates = None
        self.window.show_lyrics()
        dialog = self.window.lyrics_window
        dialog.reject()
        self.application.processEvents()
        release.set()
        deadline = time.monotonic()+3
        while self.window.jobs and time.monotonic() < deadline:
            self.application.processEvents()
        self.assertFalse(self.window.jobs)
        self.assertIsNone(self.window.lyrics_window)
        self.assertEqual(self.window.current, ident)

    def test_replacement_dialog_allows_editing_query_after_empty_search(self):
        callbacks = []
        with patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: callbacks.append(done)):
            dialog = module.SearchDialog('Artist Song', self.window)
            callbacks[0]([])
            self.assertIn('ничего не найдено', dialog.info.text())
            dialog.query.setText('Исполнитель Другая песня')
            dialog.run_search()
            callbacks[1]([dict(title='Нужная песня', url='https://youtu.be/result', duration=180, channel='Artist')])
            self.assertEqual(dialog.list.count(), 1)
            dialog.list.setCurrentRow(0)
            dialog.accept()
        self.assertEqual(dialog.choice['url'], 'https://youtu.be/result')

    def test_replacement_dialog_can_accept_youtube_link_without_search(self):
        with patch.object(self.window, 'run_async') as network:
            dialog = module.SearchDialog('', self.window)
            dialog.manual.setText('https://music.yandex.ru/album/1/track/2')
            dialog.choose_manual()
            self.assertIsNone(dialog.choice)
            dialog.manual.setText('https://youtu.be/example')
            dialog.choose_manual()
        network.assert_not_called()
        self.assertEqual(dialog.choice['url'], 'https://youtu.be/example')

    def test_spotify_replacement_resolves_source_url_and_searches_youtube(self):
        url = 'https://open.spotify.com/track/68zS1pu1EGdiQQ5pZf4A00?si=example'
        ident = self.window.store.add(url)
        self.window.store.update(ident, status='Нужна замена')
        self.window.refresh()
        self.window.list.setCurrentRow(0)
        metadata = dict(artist='Artist', track='Song', title='Artist — Song', duration=0)
        result = dict(title='Artist — Song', url='https://youtu.be/abcdefghijk', duration=180, channel='Artist')

        def inspect_dialog(dialog):
            self.assertEqual(dialog.query.text(), 'Artist Song')
            self.assertEqual(dialog.list.count(), 1)
            return 0

        with patch.object(module, 'spotify_search_metadata', return_value=metadata) as lookup, \
                patch.object(module, 'search', return_value=[result]) as search, \
                patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: done(fn())), \
                patch.object(module.SearchDialog, 'exec', new=inspect_dialog):
            self.window.find_version()
        lookup.assert_called_once()
        self.assertEqual(lookup.call_args.args[0].split('?')[0], url.split('?')[0])
        search.assert_called_once_with('Artist Song')
        self.assertEqual(self.window.store.get(ident)['title'], 'Artist — Song')

    def test_failed_metadata_lookup_does_not_search_for_the_source_url(self):
        calls = []
        with patch.object(self.window, 'run_async', side_effect=lambda fn, done, failed=None: calls.append((done, failed))):
            dialog = module.SearchDialog('', self.window, 'https://music.yandex.ru/album/1/track/2', lambda: None)
            self.assertEqual(len(calls), 1)
            calls[0][1]('Яндекс ограничил доступ (HTTP 451).')
            self.assertEqual(dialog.query.text(), '')
            self.assertIn('451', dialog.info.text())
            self.assertTrue(dialog.search_button.isEnabled())
            dialog.reject()

    def test_delete_current_track_removes_file_and_plays_next(self):
        from PySide6.QtWidgets import QMessageBox
        first, second = self.ready('a'), self.ready('b')
        folder = module.APP/'tracks'
        folder.mkdir(exist_ok=True)
        audio = folder/(first+'.mp3')
        audio.write_bytes(b'test audio')
        self.window.store.update(first,path=str(audio))
        self.window.play_row(self.window.store.get(first))
        self.window.list.setCurrentRow(0)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
            self.window.delete_selected()
        self.assertIsNone(self.window.store.get(first))
        self.assertFalse(audio.exists())
        self.assertEqual(self.window.current,second)
        self.assertEqual(self.window.history_list.count(),0)

    def test_delete_confirmation_can_be_cancelled(self):
        from PySide6.QtWidgets import QMessageBox
        ident=self.ready()
        self.window.list.setCurrentRow(0)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.No):
            self.window.delete_selected()
        self.assertIsNotNone(self.window.store.get(ident))

    def test_history_delete_updates_profiles(self):
        from PySide6.QtWidgets import QMessageBox
        ident=self.ready()
        self.window.store.rate(ident,8,'remove')
        self.window.store.update(ident,status='Прослушано')
        self.window.refresh()
        self.window.tabs.setCurrentIndex(2)
        self.window.history_list.setCurrentRow(0)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
            self.window.delete_selected()
        self.assertEqual(self.window.history_list.count(),0)
        self.assertEqual(self.window.store.profiles(),[])
        self.assertIsNone(self.window.review_id)

    def test_yandex_session_preference_and_direct_retry_are_saved(self):
        self.window.yandex_auth.setCurrentIndex(self.window.yandex_auth.findData('firefox'))
        self.assertEqual(module.load_config(module.APP)['yandex_auth'],'firefox')
        ident=self.window.store.add('https://music.yandex.ru/album/43917005/track/155671332')
        self.window.store.update(ident,status='Ошибка Яндекса',replacement='https://youtu.be/old')
        self.window.refresh();self.window.list.setCurrentRow(0)
        self.window.retry_selected()
        row=self.window.store.get(ident)
        self.assertEqual(row['status'],'Ожидает загрузки')
        self.assertEqual(row['replacement'],'')
        self.assertIn(ident,self.window.down.submitted)

    def test_yandex_profile_choice_and_session_check_show_safe_result(self):
        self.window.yandex_auth.setCurrentIndex(self.window.yandex_auth.findData('firefox'))
        self.window.set_yandex_profile('C:/TestFirefoxProfile')
        self.assertEqual(module.load_config(module.APP)['yandex_profiles']['firefox'],'C:/TestFirefoxProfile')
        with patch('app.check_session',return_value='Сессия найдена') as check, patch.object(self.window,'run_async',side_effect=lambda fn,done,failed=None:done(fn())):
            self.window.check_yandex_session()
        self.assertEqual(check.call_args.args[0]['yandex_profiles']['firefox'],'C:/TestFirefoxProfile')
        self.assertEqual(self.window.yandex_session_info.text(),'Сессия найдена')

    def test_canceled_redemption_stops_current_song_deletes_files_and_plays_next(self):
        first=self.window.store.add('https://youtu.be/first','Viewer','order-first')
        cache=module.APP/'tracks';cache.mkdir(exist_ok=True)
        audio=cache/(first+'.mp3');audio.write_bytes(b'audio')
        cover=cache/(first+'.cover.png');cover.write_bytes(b'cover placeholder')
        self.window.store.update(first,status='Готово',path=str(audio),cover_path=str(cover))
        second=self.ready('Viewer')
        self.window.store.rate(first,10);self.window.store.rate(second,2)
        self.window.play_row(self.window.store.get(first))
        self.window.redemption_updated({'id':'order-first','status':'fulfilled'})
        self.assertIsNotNone(self.window.store.get(first))
        self.window.redemption_updated({'id':'order-first','status':'canceled'})
        self.assertIsNone(self.window.store.get(first))
        self.assertFalse(audio.exists());self.assertFalse(cover.exists())
        self.assertEqual(self.window.current,second)
        self.assertEqual(self.window.store.profiles()[0]['average'],2)
        self.assertFalse(self.window.store.update_download(first,status='Готово'))
        self.window.redeem({'id':'order-first','user_name':'Viewer','user_input':'https://youtu.be/first'})
        self.assertEqual(len(self.window.store.rows()),1)

    def test_cancel_before_add_from_selected_reward_prevents_late_order(self):
        self.window.active_reward_limits={'music':120}
        self.window.redemption_updated({'id':'early-cancel','status':'canceled','reward':{'id':'music'}})
        self.window.redeem({'id':'early-cancel','user_name':'Viewer','user_input':'https://youtu.be/song','reward':{'id':'music'}})
        self.assertEqual(self.window.store.rows(),[])
        self.assertEqual(self.window.down.submitted,[])

    def test_vip_profile_buttons_grant_reset_and_remove_local_priority(self):
        self.ready('Viewer')
        self.window.tabs.setCurrentIndex(1)
        self.window.profiles.setCurrentRow(0)
        self.window.vip_grant_button.click()
        profile=self.window.store.profiles()[0]
        self.assertEqual((profile['vip'],profile['vip_used']),(1,0))
        for _ in range(3):self.window.store.add('https://youtu.be/song','Viewer')
        self.window.refresh()
        self.assertIn('0/3',self.window.vip_info.text())
        self.window.vip_reset_button.click()
        self.assertEqual(self.window.store.profiles()[0]['vip_used'],0)
        self.window.vip_remove_button.click()
        self.assertEqual(self.window.store.profiles()[0]['vip'],0)
        last=self.window.store.add('https://youtu.be/last','Viewer')
        self.assertEqual(self.window.store.get(last)['vip_priority'],0)


if __name__ == '__main__':
    unittest.main()
