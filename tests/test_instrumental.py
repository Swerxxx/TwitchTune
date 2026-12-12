"""Offline portable-model and real GUI-worker integration (opt-in model path)."""
import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tests import test_app


class InstrumentalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_app.AppTests.setUpClass()
        cls.application = test_app.AppTests.application

    setUp = test_app.AppTests.setUp
    tearDown = test_app.AppTests.tearDown
    ready = test_app.AppTests.ready

    def test_portable_missing_model_never_downloads(self):
        import instrumental
        with patch.object(sys, '_twitchtune_portable', True, create=True), patch.object(instrumental.requests, 'get') as network:
            with self.assertRaisesRegex(ValueError, 'Модель инструментала'):
                instrumental.model_file(self.folder.name, lambda: False)
            network.assert_not_called()

    def test_progress_cancel_and_stale_callbacks(self):
        window = self.window
        ident = self.ready()
        window.play_row(window.store.get(ident))
        with patch.object(window, 'run_async') as work:
            window.toggle_instrumental()
        def render(*args, progress):
            progress('Обработка: 12 с аудио · отменить')
            return Path(self.folder.name) / 'beat.mp3'
        with patch('instrumental_setup.load_instrumental', return_value=render):
            work.call_args.args[0]()
        self.application.processEvents()
        self.assertIn('12 с', window.mix_button.text())
        window.toggle_instrumental()
        work.call_args.args[1](Path(self.folder.name) / 'beat.mp3')
        self.assertFalse(window.mix_active)
        self.assertEqual(window.mix_button.text(), 'Бит')

    def test_first_click_pauses_source_and_preserves_play_intent(self):
        window = self.window
        ident = self.ready()
        window.play_row(window.store.get(ident))
        window.player.setPosition(11999)
        with patch.object(window, 'run_async') as work:
            window.toggle_instrumental()
        # Even if rendering exceeds the remaining 1 ms, source cannot finish.
        self.assertEqual(window.player.playbackState(), test_app.QMediaPlayer.PausedState)
        self.assertEqual(window.current, ident)
        window.media_status(test_app.QMediaPlayer.EndOfMedia)
        self.assertEqual(window.current, ident)
        self.assertFalse(window.mix_job.is_set())
        window.toggle()
        window.toggle()
        work.call_args.args[1](Path(self.folder.name) / 'beat.mp3')
        window.media_status(test_app.QMediaPlayer.LoadedMedia)
        self.assertEqual(window.player.position(), 11999)
        self.assertEqual(window.player.playbackState(), test_app.QMediaPlayer.PlayingState)
        self.assertEqual(window.current, ident)

    def test_cancel_restores_original_playback(self):
        window = self.window
        ident = self.ready()
        window.play_row(window.store.get(ident))
        window.player.setPosition(500)
        with patch.object(window, 'run_async') as work:
            window.toggle_instrumental()
        window.toggle_instrumental()
        work.call_args.args[1](None)
        self.assertEqual(window.player.position(), 500)
        self.assertEqual(window.player.playbackState(), test_app.QMediaPlayer.PlayingState)
        self.assertFalse(window.mix_active)

    def test_new_track_plays_and_finishes_while_cancelled_old_worker_unwinds(self):
        window = self.window
        first, second = self.ready(), self.ready('second')
        window.play_row(window.store.get(first))
        with patch.object(window, 'run_async') as work:
            window.toggle_instrumental()
        old_job = window.mix_job
        window.play_row(window.store.get(second))
        self.assertTrue(old_job.is_set())
        self.assertIsNone(window.mix_pending_playback)
        window.toggle()
        self.assertEqual(window.player.playbackState(), test_app.QMediaPlayer.PausedState)
        window.toggle()
        self.assertEqual(window.player.playbackState(), test_app.QMediaPlayer.PlayingState)
        with patch.object(window, 'finish_current') as finish:
            window.media_status(test_app.QMediaPlayer.EndOfMedia)
            finish.assert_called_once_with('Прослушано', advance=False)
        work.call_args.args[1](Path(self.folder.name) / 'old.mp3')
        self.assertEqual(Path(window.player.source.toLocalFile()), Path(window.store.get(second)['path']))
        self.assertFalse(window.mix_active)

    def test_load_timeout_survives_pause_and_restores_original(self):
        window = self.window
        ident = self.ready()
        original = window.store.get(ident)['path']
        window.play_row(window.store.get(ident))
        window.player.errorString = lambda: ''
        window.player.setPosition(1200)
        timers = []
        with patch.object(test_app.module.QTimer, 'singleShot', side_effect=lambda delay, fn: timers.append(fn)), patch.object(test_app.module.QMessageBox, 'warning') as warning:
            window.switch_mix(str(Path(self.folder.name) / 'beat.mp3'), instrumental=True)
            window.toggle()
            timers[0]()
            self.assertFalse(window.mix_active)
            self.assertEqual(Path(window.player.source.toLocalFile()), Path(original))
            warning.assert_called_once()
            self.assertEqual(window.mix_transition, (1200, False))
            window.media_status(test_app.QMediaPlayer.LoadedMedia)
            self.assertEqual(window.player.position(), 1200)
            # A stale instrumental timer cannot interrupt the restored track.
            timers[0]()
            self.assertIsNone(window.mix_transition)

    @unittest.skipUnless(os.environ.get('TWITCHTUNE_TEST_MODEL'), 'Set TWITCHTUNE_TEST_MODEL for real ONNX GUI integration')
    def test_real_gui_worker_portable_offline_render(self):
        import instrumental
        import numpy as np
        model = Path(os.environ['TWITCHTUNE_TEST_MODEL'])
        root = Path(self.folder.name) / 'package'
        models = root / 'assets' / 'models'
        models.mkdir(parents=True)
        (models / instrumental.MODEL_NAME).symlink_to(model)
        ident = self.ready()
        source = Path(self.window.store.get(ident)['path'])
        samples = (np.sin(np.arange(88200) * (2 * np.pi * 440 / 44100)) * 3000).astype('<i2')
        with wave.open(str(source), 'wb') as audio:
            audio.setnchannels(2)
            audio.setsampwidth(2)
            audio.setframerate(44100)
            audio.writeframes(np.repeat(samples[:, None], 2, axis=1).tobytes())
        self.window.play_row(self.window.store.get(ident))
        self.window.player.pause()
        self.window.player.setPosition(1200)
        errors = []
        with patch.object(sys, '_twitchtune_portable', True, create=True), patch.object(instrumental, '__file__', str(root / 'instrumental.py')), patch.object(instrumental.requests, 'get', side_effect=AssertionError('Network forbidden')), patch.object(test_app.module.QMessageBox, 'warning', side_effect=lambda *args: errors.append(args[-1])):
            self.window.mix_button.click()
            deadline = time.monotonic() + 90
            while self.window.mix_job is not None and time.monotonic() < deadline:
                self.application.processEvents()
                time.sleep(.01)
            self.assertIsNone(self.window.mix_job, 'GUI worker timed out')
            self.assertEqual(errors, [])
            self.assertTrue(self.window.mix_active)
            output = Path(self.window.player.source.toLocalFile())
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 1000)
            self.window.media_status(test_app.QMediaPlayer.LoadedMedia)
            self.assertEqual(self.window.player.position(), 1200)
            self.assertEqual(self.window.player.playbackState(), test_app.QMediaPlayer.PausedState)
