"""Mocked GUI integration checks for the opt-in MVSEP route."""
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_app


class MVSEPGUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_app.AppTests.setUpClass()
        cls.application = test_app.AppTests.application

    setUp = test_app.AppTests.setUp
    tearDown = test_app.AppTests.tearDown
    ready = test_app.AppTests.ready

    def test_enabled_mode_calls_cloud_and_never_local_uvr(self):
        window = self.window
        ident = self.ready()
        window.play_row(window.store.get(ident))
        window.player.setPosition(1470)
        window.cfg['mvsep_enabled'] = True
        calls = []

        def fake_async(work, done, failed=None):
            calls.append((work, done, failed))

        output = Path(self.folder.name) / 'beat.mp3'
        output.write_bytes(b'mock audio')
        with patch('app.get_mvsep_key', return_value='test-token'), \
             patch('mvsep_provider.render', return_value=str(output)) as cloud, \
             patch('instrumental_setup.load_instrumental', side_effect=AssertionError('local UVR selected')), \
             patch.object(window, 'run_async', side_effect=fake_async):
            window.toggle_instrumental()
            self.assertEqual(len(calls), 1)
            result = calls[0][0]()
            self.assertEqual(result, str(output))
            cloud.assert_called_once()
            args, kwargs = cloud.call_args
            self.assertEqual(args[0], window.mix_original)
            self.assertEqual(Path(args[1]), (Path(self.folder.name) / (ident + '.stems')).resolve())
            self.assertEqual(args[2], 'test-token')
            self.assertEqual(kwargs['duration'], 12.0)
            calls[0][1](result)
            window.media_status(test_app.QMediaPlayer.LoadedMedia)
        self.assertTrue(window.mix_active)
        self.assertEqual(window.player.position(), 1470)
        self.assertEqual(Path(window.player.source.toLocalFile()), output)

    def test_cloud_failure_restores_original_position_and_play_state(self):
        window = self.window
        ident = self.ready()
        window.play_row(window.store.get(ident))
        window.player.setPosition(2460)
        window.cfg['mvsep_enabled'] = True
        callbacks = []
        warnings = []

        def fake_async(work, done, failed=None):
            callbacks.append((work, done, failed))

        with patch('app.get_mvsep_key', return_value='test-token'), \
             patch('mvsep_provider.render', side_effect=RuntimeError('network failed')), \
             patch('instrumental_setup.load_instrumental', side_effect=AssertionError('local UVR selected')), \
             patch.object(window, 'run_async', side_effect=fake_async), \
             patch.object(test_app.module.QMessageBox, 'warning', side_effect=lambda *args: warnings.append(args[-1])):
            window.toggle_instrumental()
            work, done, failed = callbacks[0]
            with self.assertRaisesRegex(RuntimeError, 'network failed'):
                work()
            failed('network failed')

        self.assertEqual(window.player.position(), 2460)
        self.assertEqual(window.player.playbackState(), test_app.QMediaPlayer.PlayingState)
        self.assertEqual(Path(window.player.source.toLocalFile()), Path(window.mix_original))
        self.assertFalse(window.mix_active)
        self.assertEqual(len(warnings), 1)
