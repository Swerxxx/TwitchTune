"""One instance per application. Create, replace and close on the Qt GUI thread."""
import ctypes
from ctypes import wintypes
import logging
import re
import sys

from PySide6.QtCore import QAbstractNativeEventFilter

ACTIONS = ('current', 'rating', 'queue', 'all')
MODS = {'ALT': 1, 'CTRL': 2, 'SHIFT': 4}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312


def parse(text):
    if isinstance(text, str) and text.isascii():
        *mods, key = [part.strip().upper() for part in text.split('+')]
        if (len(set(mods)) == len(mods) and set(mods) <= MODS.keys()
                and re.fullmatch(r'[A-Z0-9]|F(?:[1-9]|1[013-9]|2[0-4])', key)
                and (mods or len(key) > 1)):
            return sum(MODS[m] for m in mods), ord(key) if len(key) == 1 else 111 + int(key[1:])
    raise ValueError(f'Некорректное сочетание клавиш: {text!r}')


class WidgetHotkeys(QAbstractNativeEventFilter):
    def __init__(self, app, toggle, *, api=None):
        super().__init__()
        if api is None and sys.platform == 'win32':
            api = ctypes.WinDLL('user32', use_last_error=True)
        self.api = api
        self.app = app
        self.toggle = toggle
        self.ids = {}
        self.actions = {}
        self.pending = set()
        self.next_id = 0x4000
        app.installNativeEventFilter(self)
        app.aboutToQuit.connect(self.close)

    def replace(self, bindings, persist=None):
        """Replace the full map. Missing actions and empty strings disable a key.
        persist(bindings) must write atomically or raise before changing settings.
        """
        if self.app is None:
            raise RuntimeError('Hotkey manager closed')
        if not isinstance(bindings, dict) or bindings.keys() - set(ACTIONS):
            raise ValueError('Неизвестный формат горячих клавиш')
        wanted = {}
        for action, text in bindings.items():
            if text == '':
                continue
            chord = parse(text)
            if chord in wanted:
                raise ValueError(f'Сочетание указано дважды: {text}')
            wanted[chord] = action
        if wanted and self.api is None:
            raise OSError('Глобальные горячие клавиши доступны только в Windows')

        # Retain shared chords even if the two actions swap keys.
        added = {}
        try:
            for chord, action in wanted.items():
                if chord in self.ids:
                    continue
                ident = self.next_id
                if ident > 0xBFFF:
                    raise OSError('Перезапустите приложение для замены горячих клавиш')
                mods, key = chord
                if not self.api.RegisterHotKey(None, ident, mods | MOD_NOREPEAT, key):
                    raise OSError(f'Не удалось зарегистрировать {bindings[action]} ({action})')
                self.next_id += 1
                added[chord] = ident
            if persist is not None:
                persist(dict(bindings))
        except Exception:
            self._release(added.values())
            raise

        previous = self.ids
        registered = previous | added
        self.ids = {c: registered[c] for c in wanted}
        self.actions = {self.ids[c]: action for c, action in wanted.items()}
        self._release(set(previous.values()) - self.actions.keys())

    def _release(self, ids):
        self.pending.update(ids)
        for ident in self.pending.copy():
            if self.api.UnregisterHotKey(None, ident):
                self.pending.remove(ident)
            else:
                logging.warning('UnregisterHotKey failed for id %s', ident)

    def close(self):
        if self.app is not None:
            self.app.removeNativeEventFilter(self)
            self.app = None
        self.actions.clear()
        self._release(self.ids.values())
        self.ids.clear()

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) == b'windows_dispatcher_MSG' and int(message):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and not msg.hWnd and msg.wParam in self.actions:
                self.toggle(self.actions[msg.wParam])
                return True, 0
        return False, 0
