import ctypes
from ctypes import wintypes
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, call

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QByteArray
from PySide6.QtWidgets import QApplication
from core import load_config, save_config
from widget_hotkeys import WidgetHotkeys, WM_HOTKEY, parse


class HotkeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = Mock()
        self.toggle = Mock()
        self.keys = WidgetHotkeys(self.app, self.toggle, api=self.api)
        self.addCleanup(self.keys.close)

    def send(self, ident, code=WM_HOTKEY):
        msg = wintypes.MSG(message=code, wParam=ident)
        return self.keys.nativeEventFilter(QByteArray(b'windows_dispatcher_MSG'), ctypes.addressof(msg))

    def test_validate_before_registration(self):
        for text in ('A', 'F12', 'Ctrl+F25', 'Ctrl+Ctrl+T', 'Alt+Я', 'Win+T', None, 'Ctrl+'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.keys.replace({'current': 'Ctrl+T', 'rating': text})
        with self.assertRaises(ValueError):
            self.keys.replace({'current': 'ctrl+ALT+T', 'queue': 'Alt + Ctrl + t'})
        self.api.RegisterHotKey.assert_not_called()
        self.assertEqual(parse('F24'), (0, 0x87))

    def test_dispatch_swap_and_close(self):
        self.keys.replace({'rating': 'Ctrl+1', 'queue': 'Alt+F9'})
        a, b = [c.args[1] for c in self.api.RegisterHotKey.call_args_list]
        self.assertEqual(self.api.RegisterHotKey.call_args_list,
                         [call(None, a, 0x4002, 49), call(None, b, 0x4001, 0x78)])
        self.assertEqual(self.send(a, 0x100), (False, 0))
        self.assertEqual(self.send(99), (False, 0))
        self.assertEqual(self.send(a), (True, 0))
        self.keys.replace({'rating': 'Alt+F9', 'queue': 'Ctrl+1'})
        self.send(a)
        self.assertEqual(self.toggle.call_args_list, [call('rating'), call('queue')])
        self.assertEqual(self.api.RegisterHotKey.call_count, 2)
        self.api.UnregisterHotKey.assert_not_called()
        self.keys.replace({'rating': '', 'queue': 'Ctrl+1'})
        self.assertEqual(self.send(b), (False, 0))
        self.keys.close()
        self.keys.close()
        self.assertEqual(self.api.UnregisterHotKey.call_args_list, [call(None, b), call(None, a)])
        self.assertEqual(self.send(a), (False, 0))

    def test_conflict_and_disk_failure_keep_old_map(self):
        self.keys.replace({'all': 'Ctrl+F1'})
        old = self.api.RegisterHotKey.call_args.args[1]
        persist = Mock(side_effect=OSError('disk full'))
        self.api.RegisterHotKey.side_effect = [True, False, True]
        with self.assertRaisesRegex(OSError, 'Shift'):
            self.keys.replace({'current': 'F3', 'rating': 'Shift+F2'}, persist)
        persist.assert_not_called()
        with self.assertRaisesRegex(OSError, 'disk full'):
            self.keys.replace({'queue': 'Ctrl+5'}, persist)
        self.assertEqual(self.api.UnregisterHotKey.call_args_list,
                         [call(None, old + 1), call(None, old + 2)])
        self.send(old)
        self.toggle.assert_called_once_with('all')

    def test_config_round_trip(self):
        bindings = dict(current='Ctrl+1', rating='Ctrl+2', queue='Ctrl+3', all='Ctrl+4')
        with tempfile.TemporaryDirectory() as folder:
            self.keys.replace(bindings, lambda b: save_config(folder, {'widget_hotkeys': b}))
            self.keys.replace({})
            self.keys.replace(load_config(folder)['widget_hotkeys'])
        for c in self.api.RegisterHotKey.call_args_list[-4:]:
            self.send(c.args[1])
        self.assertEqual(self.toggle.call_args_list, [call(k) for k in bindings])

    @unittest.skipUnless(sys.platform == 'win32', 'requires Windows desktop')
    def test_windows_hwnd_message_and_release(self):
        keys = WidgetHotkeys(self.app, self.toggle)
        self.addCleanup(keys.close)
        keys.replace({'current': 'Ctrl+Alt+Shift+F23'})
        ident = next(iter(keys.actions))
        from PySide6.QtTest import QTest
        self.assertTrue(keys.hwnd)
        self.assertTrue(keys.api.PostMessageW(keys.hwnd, WM_HOTKEY, ident, 0))
        QTest.qWait(30)
        self.toggle.assert_not_called()
        self.assertTrue(keys.api.PostMessageW(keys.hwnd, WM_HOTKEY, ident, (0x86 << 16) | 7))
        QTest.qWait(150)
        self.toggle.assert_called_once_with('current')
        keys.close()
        self.assertFalse(keys.pending)
        self.assertFalse(keys.hwnd)
        other=WidgetHotkeys(self.app,self.toggle)
        self.addCleanup(other.close)
        other.replace({'all':'Ctrl+Alt+Shift+F23'})
        self.assertTrue(other.hwnd)
        other.close()
