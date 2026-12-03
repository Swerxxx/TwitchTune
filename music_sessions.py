"""User-scoped, encrypted snapshots of explicitly connected music sessions."""
import ctypes
from ctypes import wintypes
from http.cookiejar import Cookie
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time
from threading import Lock

_snapshot_lock = Lock()

MAX_AGE = 14 * 24 * 60 * 60
MAX_SIZE = 1024 * 1024
COOKIE_FIELDS = (
    'version', 'name', 'value', 'port', 'port_specified', 'domain', 'domain_specified',
    'domain_initial_dot', 'path', 'path_specified', 'secure', 'expires', 'discard',
    'comment', 'comment_url', 'rfc2109',
)


class DataBlob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]


def windows_protect(data, *, decrypt=False):
    if os.name != 'nt':
        raise OSError('Windows user protection is unavailable.')
    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    output = DataBlob()
    crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    transform = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    transform.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob)]
    transform.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if not transform(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree(output.data)


def snapshot_path(settings, service):
    directory = settings.get('_local_auth_directory')
    if service != 'vk' or not directory:
        return None
    return Path(directory) / (service + '.dpapi')


def clear_snapshot(settings, service):
    path = snapshot_path(settings, service)
    with _snapshot_lock:
        if path and settings.get('_vk_session_current', lambda: True)():
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def profile_key(settings, service):
    mode = settings.get(service + '_auth')
    profiles = settings.get(service + '_profiles')
    return [mode, settings.get(service + '_cookie_file', '') if mode == 'cookies' else
            profiles.get(mode, '') if isinstance(profiles, dict) else '']


def read_protected(path):
    if path.stat().st_size > MAX_SIZE:
        raise ValueError('Protected data is too large.')
    return json.loads(windows_protect(path.read_bytes(), decrypt=True))


def write_protected(path, data):
    temporary = None
    try:
        encrypted = windows_protect(json.dumps(data, separators=(',', ':')).encode())
        if len(encrypted) > MAX_SIZE:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(prefix=path.stem + '-', suffix='.tmp', dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(encrypted)
        temporary.replace(path)
    finally:
        if temporary:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def load_snapshot(settings, service, allowed, authenticated):
    path = snapshot_path(settings, service)
    if not path or not settings.get('_vk_session_current', lambda: True)():
        return []
    try:
        data = read_protected(path)
        if data['source'] != profile_key(settings, service) or not 0 <= time.time() - data['saved'] < MAX_AGE:
            return []
        cookies = [Cookie(rest={}, **item) for item in data['cookies']]
        scoped = [cookie for cookie in cookies if allowed(cookie.domain) and not cookie.is_expired()]
        return scoped if authenticated(scoped) else []
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return []


def save_snapshot(settings, service, cookies):
    path = snapshot_path(settings, service)
    if not path:
        return
    try:
        data = {'source': profile_key(settings, service), 'saved': time.time(),
                'cookies': [{field: getattr(cookie, field) for field in COOKIE_FIELDS} for cookie in cookies]}
        with _snapshot_lock:
            if settings.get('_vk_session_current', lambda: True)():
                write_protected(path, data)
    except (OSError, ValueError, TypeError):
        pass


def scoped_session(settings, service, read, allowed, authenticated, *, refresh=False):
    cached = load_snapshot(settings, service, allowed, authenticated)
    if cached and not refresh:
        return cached
    try:
        cookies = [cookie for cookie in read() if allowed(cookie.domain) and not cookie.is_expired()]
    except Exception:
        if cached:
            return cached
        raise
    if authenticated(cookies):
        save_snapshot(settings, service, cookies)
        return cookies
    clear_snapshot(settings, service)
    return []
