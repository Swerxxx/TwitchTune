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


class NativeHotkeyWindow:
    """Invisible Win32 message-only HWND, independent of Qt platform plugin.

    RegisterHotKey(NULL, ...) depends on the thread-message path of the Qt
    dispatcher, which can discard WM_HOTKEY in offscreen/hosted contexts.
    Binding to an HWND makes Windows call a real WndProc instead. No thread,
    global input hook, polling loop, or keyboard interception is needed.
    """
    def __init__(self,api,receive):
        self.api=api
        self.hwnd=None
        self.name=f'TwitchTune.Hotkeys.{id(self):x}'
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.GetModuleHandleW.argtypes=[wintypes.LPCWSTR]
        kernel.GetModuleHandleW.restype=wintypes.HMODULE
        self.module=kernel.GetModuleHandleW(None)
        result_type=ctypes.c_ssize_t
        proc_type=ctypes.WINFUNCTYPE(result_type,wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM)
        api.DefWindowProcW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
        api.DefWindowProcW.restype=result_type
        @proc_type
        def procedure(hwnd,msg,wparam,lparam):
            if msg==WM_HOTKEY:
                try: receive(int(wparam),int(lparam))
                except Exception:logging.exception('Widget hotkey callback failed')
                return 0
            return api.DefWindowProcW(hwnd,msg,wparam,lparam)
        self.procedure=procedure # Keep ctypes callback alive until HWND is destroyed.
        class WNDCLASS(ctypes.Structure):
            _fields_=[('style',wintypes.UINT),('lpfnWndProc',proc_type),('cbClsExtra',ctypes.c_int),('cbWndExtra',ctypes.c_int),('hInstance',wintypes.HINSTANCE),('hIcon',wintypes.HANDLE),('hCursor',wintypes.HANDLE),('hbrBackground',wintypes.HANDLE),('lpszMenuName',wintypes.LPCWSTR),('lpszClassName',wintypes.LPCWSTR)]
        api.RegisterClassW.argtypes=[ctypes.POINTER(WNDCLASS)];api.RegisterClassW.restype=wintypes.ATOM
        api.UnregisterClassW.argtypes=[wintypes.LPCWSTR,wintypes.HINSTANCE];api.UnregisterClassW.restype=wintypes.BOOL
        api.CreateWindowExW.argtypes=[wintypes.DWORD,wintypes.LPCWSTR,wintypes.LPCWSTR,wintypes.DWORD,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wintypes.HWND,wintypes.HMENU,wintypes.HINSTANCE,wintypes.LPVOID]
        api.CreateWindowExW.restype=wintypes.HWND
        api.DestroyWindow.argtypes=[wintypes.HWND];api.DestroyWindow.restype=wintypes.BOOL
        api.RegisterHotKey.argtypes=[wintypes.HWND,ctypes.c_int,wintypes.UINT,wintypes.UINT];api.RegisterHotKey.restype=wintypes.BOOL
        api.UnregisterHotKey.argtypes=[wintypes.HWND,ctypes.c_int];api.UnregisterHotKey.restype=wintypes.BOOL
        api.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM];api.PostMessageW.restype=wintypes.BOOL
        self.wc=WNDCLASS(0,self.procedure,0,0,self.module,None,None,None,None,self.name)
        if not api.RegisterClassW(ctypes.byref(self.wc)):
            raise OSError('Не удалось создать класс окна горячих клавиш')
        self.hwnd=api.CreateWindowExW(0,self.name,None,0,0,0,0,0,wintypes.HWND(-3),None,self.module,None)
        if not self.hwnd:
            api.UnregisterClassW(self.name,self.module)
            raise OSError('Не удалось создать окно горячих клавиш')

    def close(self):
        if self.hwnd:
            if not self.api.DestroyWindow(self.hwnd):
                logging.warning('DestroyWindow failed for widget hotkey receiver')
                return
            self.hwnd=None
            if not self.api.UnregisterClassW(self.name,self.module):
                logging.warning('UnregisterClassW failed for widget hotkey receiver')


class WidgetHotkeys(QAbstractNativeEventFilter):
    def __init__(self, app, toggle, *, api=None):
        super().__init__()
        self.real_native = api is None and sys.platform == 'win32'
        self.window = None
        if self.real_native:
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

        if wanted and self.real_native and self.window is None:
            self.window = NativeHotkeyWindow(self.api, self.receive)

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
                if not self.api.RegisterHotKey(self.hwnd, ident, mods | MOD_NOREPEAT, key):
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

    @property
    def hwnd(self):
        return self.window.hwnd if self.window else None

    def receive(self,ident,lparam):
        action=self.actions.get(ident)
        if action and any(i==ident and mods==(lparam & 0xFFFF) and key==((lparam >> 16)&0xFFFF) for (mods,key),i in self.ids.items()):
            self.toggle(action)

    def _release(self, ids):
        self.pending.update(ids)
        for ident in self.pending.copy():
            if self.api.UnregisterHotKey(self.hwnd, ident):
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
        if self.window:
            self.window.close()

    def nativeEventFilter(self, event_type, message):
        # Test doubles use the original thread-message filter; real Windows
        # uses the HWND WndProc and must never dispatch the message twice.
        if not self.real_native and bytes(event_type) == b'windows_dispatcher_MSG' and int(message):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and not msg.hWnd and msg.wParam in self.actions:
                self.toggle(self.actions[msg.wParam])
                return True, 0
        return False, 0
