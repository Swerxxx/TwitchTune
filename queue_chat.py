"""Opt-in, outbound-only Twitch chat integration. No Telegram/Twitch secrets."""
import json
import logging
import os
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

LOG = logging.getLogger(__name__)
SERVICE = 'TwitchTune.ChatQueuePublisher'
LOGIN = re.compile(r'[a-z0-9_]{1,25}', re.ASCII)


def normalize_endpoint(value):
    endpoint = str(value or '').strip().rstrip('/')
    try:
        u = urlsplit(endpoint)
        if (endpoint and not any(c.isspace() or ord(c) < 32 for c in endpoint)
            and u.scheme == 'https' and u.hostname and not u.username and not u.password
            and u.port in (None, 443) and u.path in ('', '/') and not u.query and not u.fragment):
            return endpoint
    except ValueError:
        pass
    raise ValueError('Укажи базовый HTTPS-адрес Worker, без /queue, паролей и параметров.')


def valid_secret(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{32,128}', value))


def read_settings(profile):
    path = profile / 'chat_queue.json'
    if not path.is_file():
        return {'endpoint': '', 'enabled': False}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Некорректные настройки очереди.')
    endpoint = normalize_endpoint(data.get('endpoint')) if data.get('endpoint') else ''
    # Old opt-in prototype settings contained only endpoint.
    enabled = data.get('enabled', bool(endpoint))
    if type(enabled) is not bool:
        raise ValueError('Некорректный режим синхронизации.')
    return {'endpoint': endpoint, 'enabled': enabled}


def save_settings(profile, endpoint, enabled, token='', *, credentials=None):
    if credentials is None:
        import keyring as credentials
    endpoint = normalize_endpoint(endpoint) if endpoint else ''
    if enabled:
        if not endpoint:
            raise ValueError('Сначала введи HTTPS-адрес Worker.')
        try:
            secret = token.strip() or credentials.get_password(SERVICE, endpoint) or ''
        except Exception:
            raise ValueError('Не удалось прочитать системное хранилище ключей.') from None
        if not valid_secret(secret):
            raise ValueError('Введи отдельный ключ записи Worker: 32–128 допустимых символов.')
        if token.strip():
            try:
                credentials.set_password(SERVICE, endpoint, secret)
            except Exception:
                raise ValueError('Не удалось сохранить ключ в системном хранилище.') from None
    profile.mkdir(parents=True, exist_ok=True)
    data = {'endpoint': endpoint, 'enabled': bool(enabled)}
    path = profile / 'chat_queue.json'
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data), encoding='utf-8')
    temp.replace(path)
    return data


def clear_settings(profile, *, credentials=None):
    if credentials is None:
        import keyring as credentials
    try:
        endpoint = read_settings(profile)['endpoint']
    except (ValueError, OSError, TypeError):
        endpoint = ''
    # Disable the profile first, even if keyring is temporarily unavailable.
    save_settings(profile, '', False, credentials=credentials)
    if endpoint:
        try:
            if credentials.get_password(SERVICE, endpoint):
                credentials.delete_password(SERVICE, endpoint)
        except Exception:
            return False
    return True


def public_title(title, source):
    if source in ('Telegram', 'MP3'):
        return 'MP3'
    value = ' '.join(''.join(' ' if unicodedata.category(c)[0] == 'C' else c
                             for c in str(title or '')).split())
    # Pending requests may use raw URLs; local paths and embedded link tokens
    # are not song metadata. Drop the whole field, not just the URL prefix.
    if re.search(r'://|www\.|[/\\]|@|\$\(|\b[\w.-]+\.(?:com|ru|net|org|io|gg|be)\b', value, re.I):
        return 'Трек без названия'
    return value.replace('|', '·')[:100] or 'Трек без названия'


def snapshot(store):
    with store.lock:
        rows = store.db.execute("""SELECT q.title,q.source,q.status,q.viewer_key,v.twitch_login
          FROM queue q LEFT JOIN viewers v USING(viewer_key)
          WHERE q.in_queue=1 AND q.status NOT IN ('Прослушано','Пропущено')
          ORDER BY q.position""").fetchall()
    result = []
    for row in rows:
        key = row['viewer_key'] or ''
        login = (row['twitch_login'] or '').lower()
        # A donation label or manually entered display name is not an identity.
        if not key.startswith('twitch:') or not LOGIN.fullmatch(login) or login == key[7:]:
            login = ''
        result.append(dict(title=public_title(row['title'], row['source']), login=login,
                           state={'Играет': 'playing', 'Ждёт оценки': 'rating'}.get(row['status'], 'waiting')))
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Publisher:
    def __init__(self, store, endpoint, secret):
        self.store, self.endpoint, self.secret = store, endpoint, secret
        self.stop_event, self.changed = threading.Event(), threading.Event()
        self.status = 'Подключение…'
        self.thread = threading.Thread(target=self._run, name='chat-queue', daemon=True)

    @classmethod
    def configured(cls, store, profile):
        if any(os.getenv(k) for k in ('TWITCHTUNE_QUEUE_URL', 'TWITCHTUNE_QUEUE_WRITE_TOKEN')):
            return cls.from_env(store)
        try:
            data = read_settings(profile)
            if not data['enabled']:
                return None
            import keyring
            endpoint = data['endpoint']
            secret = keyring.get_password(SERVICE, endpoint) or ''
            return cls.from_env(store, {'TWITCHTUNE_QUEUE_URL': endpoint, 'TWITCHTUNE_QUEUE_WRITE_TOKEN': secret})
        except Exception:
            LOG.warning('Chat queue sync disabled: cannot read local configuration or credential.')
            return None

    @classmethod
    def from_env(cls, store, env=None):
        env = os.environ if env is None else env
        endpoint = env.get('TWITCHTUNE_QUEUE_URL', '').strip().rstrip('/')
        secret = env.get('TWITCHTUNE_QUEUE_WRITE_TOKEN', '').strip()
        if not (endpoint or secret):
            return None
        try:
            endpoint = normalize_endpoint(endpoint)
            if not valid_secret(secret):
                raise ValueError()
        except ValueError:
            LOG.warning('Chat queue sync disabled: invalid HTTPS base URL or scoped write key.')
            return None
        publisher = cls(store, endpoint + '/snapshot', secret)
        publisher.thread.start()
        return publisher

    def close(self):
        self.stop_event.set()
        self.changed.set()

    def post(self, rows):
        data = json.dumps({'version': 1, 'sent': int(time.time()*1000), 'entries': rows},
                          ensure_ascii=False, separators=(',', ':')).encode()
        req = Request(self.endpoint, data=data, method='POST', headers={
            'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.secret,
            'User-Agent': 'TwitchTune-QueuePublisher/1.0 (+https://github.com/Swerxxx/TwitchTune)'})
        with build_opener(_NoRedirect()).open(req, timeout=6) as response:
            if response.status != 204:
                raise ValueError('unexpected status')

    def _run(self):
        previous, deadline, retry, backoff = None, 0, 0, 2
        while not self.stop_event.is_set():
            self.changed.clear()
            now = time.monotonic()
            if now >= retry:
                try:
                    current = snapshot(self.store)
                    if self.stop_event.is_set():
                        break
                    if current != previous or now >= deadline:
                        self.post(current)
                        self.status = 'Подключено · очередь синхронизируется'
                        previous, deadline = current, now + 120
                    retry, backoff = 0, 2
                except Exception:
                    self.status = 'Нет связи · повторная попытка'
                    if backoff == 2:
                        LOG.warning('Chat queue sync unavailable; retrying (local queue unaffected).')
                    retry, backoff = now + backoff, min(backoff * 2, 60)
            if self.stop_event.is_set():
                break
            # UI notifications wake immediately; periodic reconciliation covers background-only changes.
            self.changed.wait(max(0.1, retry - time.monotonic()) if retry else 5)
