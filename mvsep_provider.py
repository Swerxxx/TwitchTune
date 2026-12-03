"""Opt-in MVSEP cloud instrumental separation.

This module intentionally has no imports from the local UVR/ONNX pipeline.
"""
import hashlib
import json
import os
import time
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests
from mutagen.mp3 import MP3

API = 'https://mvsep.com/api'
MAX_BYTES = 100 * 1024 * 1024
MAX_SECONDS = 10 * 60
SERVICE = 'TwitchTune.MVSEP'


class MVSEPError(RuntimeError):
    pass


def _json(response):
    if 300 <= getattr(response, 'status_code', 0) < 400:
        raise MVSEPError('MVSEP перенаправил запрос. Проверь подключение и повтори.')
    response.raise_for_status()
    try:
        value = response.json()
    except (ValueError, json.JSONDecodeError):
        raise MVSEPError('MVSEP вернул некорректный ответ.') from None
    if not isinstance(value, dict):
        raise MVSEPError('MVSEP вернул некорректный ответ.')
    return value


def _assert_success(data, fallback):
    if data.get('success') not in (True, 1, '1', 'true'):
        # Never surface arbitrary server text: it can contain user input or secrets.
        raise MVSEPError(fallback)
    return data.get('data') or {}


def _safe_download_url(value):
    parsed = urlparse(value if isinstance(value, str) else '')
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise MVSEPError('MVSEP вернул недопустимую ссылку на результат.')
    return value


def _valid_mp3(path):
    try:
        audio = MP3(path)
        return bool(audio.info.length and audio.info.bitrate and Path(path).stat().st_size > 0)
    except Exception:
        return False


def cache_path(source, cache_dir):
    source = Path(source)
    digest = hashlib.sha256()
    with source.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return Path(cache_dir) / (digest.hexdigest() + '-mvsep.mp3')


def _render(source, cache_dir, token, cancelled=lambda: False, progress=lambda _: None,
            *, duration=None, session=requests, poll_interval=3, sleep=time.sleep):
    source, cache_dir = Path(source), Path(cache_dir)
    target = cache_path(source, cache_dir)
    if target.is_file():
        if _valid_mp3(target):
            progress('Готово · кэш MVSEP')
            return str(target)
        target.unlink(missing_ok=True)
    if not token:
        raise MVSEPError('Добавь API-ключ MVSEP в настройках музыки.')
    size = source.stat().st_size
    if size > MAX_BYTES:
        raise MVSEPError('MVSEP принимает файлы размером до 100 МБ.')
    if duration is None or duration <= 0:
        raise MVSEPError('Не удалось определить длительность файла. MVSEP принимает аудио до 10 минут.')
    if duration > MAX_SECONDS:
        raise MVSEPError('MVSEP принимает файлы длительностью до 10 минут.')
    profile = _json(session.get(API + '/app/user', params={'api_token': token}, timeout=(10, 30), allow_redirects=False))
    profile = _assert_success(profile, 'Не удалось проверить API-ключ MVSEP.')
    premium = profile.get('premium_enabled')
    credits = profile.get('premium_minutes')
    if premium is None or credits is None:
        raise MVSEPError('Не удалось проверить бесплатный статус аккаунта MVSEP. Обработка не запущена.')
    balance = str(credits).strip()
    if balance not in ('0', '0.0') and premium in (True, 1, '1', 'true'):
        raise MVSEPError('В аккаунте MVSEP доступны Premium-кредиты и включено их расходование. Отключи Premium usage и повтори.')
    if balance not in ('0', '0.0') and premium not in (False, 0, '0', 'false'):
        raise MVSEPError('Не удалось проверить доступные платные минуты MVSEP. Обработка не запущена.')
    if cancelled():
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    progress('Загрузка в MVSEP…')
    with source.open('rb') as audio:
        response = session.post(API + '/separation/create', data={
            'api_token': token, 'sep_type': '25', 'add_opt1': '7', 'output_format': '0',
            # is_demo omitted: documented default is false.
        }, files={'audiofile': (source.name, audio)}, timeout=(20, 180), allow_redirects=False)
    if response.is_redirect:
        raise MVSEPError('MVSEP перенаправил запрос создания. Проверь подключение и повтори.')
    job = _assert_success(_json(response), 'MVSEP не смог создать обработку.')
    job_hash = job.get('hash')
    if not isinstance(job_hash, str) or not job_hash or len(job_hash) > 200:
        raise MVSEPError('MVSEP не вернул идентификатор обработки.')
    deadline = time.monotonic() + 300
    while True:
        if cancelled() or time.monotonic() >= deadline:
            try:
                session.post(API + '/separation/cancel', data={'api_token': token, 'hash': job_hash},
                             timeout=(10, 30), allow_redirects=False)
            except requests.RequestException:
                pass
            if time.monotonic() >= deadline:
                raise MVSEPError('Ожидание MVSEP превысило 5 минут. Попробуй позже.')
            return None
        data = _json(session.get(API + '/separation/get', params={'hash': job_hash}, timeout=(10, 30), allow_redirects=False))
        status = data.get('status')
        detail = data.get('data') if isinstance(data.get('data'), dict) else {}
        if status == 'done':
            break
        if status in ('failed', 'not_found') or data.get('success') in (False, 0, '0', 'false'):
            raise MVSEPError('Обработка MVSEP завершилась ошибкой.')
        if status not in ('waiting', 'processing', 'distributing', 'merging'):
            raise MVSEPError('MVSEP вернул неизвестный статус обработки.')
        progress('Очередь MVSEP…' if status == 'waiting' else 'Обработка в MVSEP…')
        sleep(poll_interval)
    algorithm = str(detail.get('algorithm') or '')
    files = detail.get('files')
    if not isinstance(files, list):
        raise MVSEPError('MVSEP не вернул список аудиодорожек.')
    # Select only a clearly named instrumental; never guess from ordering.
    candidates = []
    for entry in files:
        if not isinstance(entry, dict):
            continue
        name = ' '.join(str(entry.get(k, '')) for k in ('name', 'label', 'type', 'stem')).casefold()
        normalized = name.strip()
        explicitly_instrumental = normalized in ('instrumental', 'instrument', 'instrum', 'music')
        mdx23c_other = algorithm.casefold().startswith('mdx23c') and normalized == 'other'
        if explicitly_instrumental or mdx23c_other:
            link = entry.get('link') or entry.get('url')
            if link:
                candidates.append(_safe_download_url(link))
    if len(candidates) != 1:
        raise MVSEPError('Не удалось однозначно определить инструментальную дорожку MVSEP.')
    url = candidates[0]
    parsed = urlparse(url)
    if parsed.hostname not in ('mvsep.com', 'www.mvsep.com', 'de.mvsep.com', 'de2.mvsep.com', 'sg.mvsep.com', 'hk.mvsep.com'):
        raise MVSEPError('MVSEP вернул ссылку с неизвестного сервера.')
    progress('Скачивание инструментала…')
    with session.get(url, stream=True, timeout=(10, 60), allow_redirects=False) as response:
        if response.is_redirect:
            raise MVSEPError('MVSEP перенаправил загрузку результата.')
        response.raise_for_status()
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.part', delete=False) as temp:
            tmp = Path(temp.name)
            total = 0
            try:
                for chunk in response.iter_content(256 * 1024):
                    if cancelled():
                        return None
                    if chunk:
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise MVSEPError('Файл результата MVSEP превышает 100 МБ.')
                        temp.write(chunk)
            finally:
                temp.close()
        try:
            if not _valid_mp3(tmp):
                raise MVSEPError('MVSEP вернул некорректный MP3-файл.')
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    progress('Готово · MVSEP')
    return str(target)


def render(source, cache_dir, token, cancelled=lambda: False, progress=lambda _: None, *,
           duration=None, session=requests, poll_interval=3, sleep=time.sleep):
    try:
        return _render(source, cache_dir, token, cancelled, progress, duration=duration,
                       session=session, poll_interval=poll_interval, sleep=sleep)
    except requests.RequestException:
        raise MVSEPError('MVSEP недоступен. Проверь соединение и повтори.') from None
