"""Synchronize Cloudflare Telegram drafts with the local TwitchTune queue."""
import json
import math
import re
import sqlite3
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

import requests
from mutagen.mp3 import MP3

from limits import MAX_TRACK_SECONDS
from telegram_support import MAX_BYTES, TelegramError


SYNC_SERVICE = 'TwitchTune.TelegramCloud'
IDENTIFIER = re.compile(r'[a-f0-9]{32}')


def cloud_origin(value):
    try:
        url = urlsplit(value.strip())
        host = url.hostname or ''
        if (url.scheme == 'https' and re.fullmatch(r'[a-z0-9][a-z0-9.-]*\.[a-z]{2,}', host)
                and url.netloc.lower() == host and url.path in ('', '/') and not url.query and not url.fragment):
            return 'https://' + host
    except ValueError:
        pass
    raise TelegramError('Укажи HTTPS-адрес Worker без пути, например https://twitchtune-bot-test.example.workers.dev.')


class CloudError(TelegramError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class CloudTelegram:
    def __init__(self, origin, key, store, folder, emit, connection):
        self.origin = cloud_origin(origin)
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', key):
            raise TelegramError('Укажи ключ синхронизации, созданный при настройке облачного бота.')
        self.key = key
        self.store = store
        self.folder = folder
        self.emit = emit
        self.connection = connection
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.http = requests.Session()
        # Cloud Telegram uses a direct Worker connection even when a VPN proxy is configured.
        self.http.trust_env = False
        self.http.headers['Authorization'] = 'Bearer ' + key
        with store.lock, store.db:
            store.db.execute('''CREATE TABLE IF NOT EXISTS cloud_telegram_redemptions (
                origin TEXT, redemption TEXT, event TEXT NOT NULL, finish TEXT,
                PRIMARY KEY (origin, redemption))''')

    def start(self):
        self.thread = threading.Thread(target=self.run, name='Telegram cloud sync', daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()

    def request(self, route, body=None, *, stream=False):
        try:
            response = self.http.request('GET' if body is None else 'POST', self.origin + '/v1/' + route,
                                         json=body, allow_redirects=False, stream=stream, timeout=(5, 15))
        except requests.RequestException:
            raise CloudError('Нет прямой связи с Cloudflare Worker. Проверь его адрес и доступность сети. '
                             'TwitchTune повторит подключение.') from None
        if response.status_code != 200:
            with response:
                try:
                    message = response.json().get('message')
                except (ValueError, AttributeError, requests.RequestException):
                    message = None
                raise CloudError(message if isinstance(message, str) else 'Ошибка синхронизации Telegram.',
                                 response.status_code)
        if stream:
            return response
        with response:
            try:
                result = response.json()
            except ValueError:
                result = None
            if not isinstance(result, dict):
                raise CloudError('Worker вернул неожиданный ответ.')
            return result

    def accept_reward(self, event, code, *, reward_priority=False):
        redemption = str(event.get('id') or '')
        twitch = str(event.get('user_id') or '')
        reward = str(event.get('reward', {}).get('id') or '')
        if not (redemption and twitch and reward):
            raise ValueError('В награде отсутствует ID Twitch, заявки или награды.')
        payload = dict(code=code, twitch=twitch, reward=reward, redemption=redemption,
                       viewer=event.get('user_name') or twitch, login=event.get('user_login'),
                       priority=reward_priority)
        with self.store.lock, self.store.db:
            self.store.db.execute('''INSERT OR IGNORE INTO cloud_telegram_redemptions
                (origin, redemption, event) VALUES (?, ?, ?)''',
                                  (self.origin, redemption, json.dumps(payload, ensure_ascii=False)))
        self.wake.set()
        # The GUI is notified only when the file has been added by the sync thread.
        return None

    def run(self):
        last_status = None
        try:
            while not self.stop.is_set():
                self.wake.clear()
                try:
                    self.sync()
                    status = 'Синхронизация с облачным ботом работает'
                except TelegramError as exc:
                    status = str(exc)
                except (OSError, sqlite3.Error):
                    status = 'Не удалось сохранить данные Telegram. Проверь доступ к папке TwitchTune.'
                except (ValueError, KeyError, TypeError):
                    status = 'Worker вернул неожиданный ответ. Проверь версию облачного бота.'
                if status != last_status and not self.stop.is_set():
                    self.emit('status', status)
                    last_status = status
                self.wake.wait(8)
        finally:
            self.http.close()

    def sync(self):
        client_id, owner, rewards = self.connection()
        options = None if rewards is None else [
            dict(id=ident, limit=limit, title=title[:300]) for ident, limit, title in rewards]
        result = self.request('sync', dict(client_id=client_id, owner=owner, rewards=options,
                                           link_orders=True, bare_order_codes=True))
        # Public snapshot carries only sanitized titles and allowlisted links; the
        # Worker stores it separately from per-viewer statistics.
        snapshot = self.store.public_queue_snapshot()
        if result.get('public_queue') is True:
            try:
                self.request('queue', snapshot)
            except CloudError as exc:
                # Queue publication must not block draft validation or reward retries.
                self.emit('log', 'Не удалось обновить общую очередь Telegram.')
        if options is not None:
            self.process_redemptions({reward['id']: reward for reward in options})
        if result['viewers'] and not self.stop.is_set():
            self.publish_stats(result['viewers'])
        for draft in result['drafts']:
            if self.stop.is_set():
                return
            self.validate_draft(draft['id'])

    def publish_stats(self, viewers):
        profiles = {profile['viewer_key']: profile for profile in self.store.profiles()}
        values = []
        for viewer in viewers:
            twitch = viewer['twitch']
            positions, waiting, playing, awaiting = self.store.queue_positions(viewer['login'], twitch_id=twitch)
            profile = profiles.get('twitch:' + twitch, {})
            values.append(dict(twitch=twitch,
                               queue=dict(positions=positions, waiting=waiting, playing=playing, awaiting=awaiting),
                               profile=dict(total=profile.get('total', 0), rated=profile.get('rated', 0),
                                            average=profile.get('average66'))))
        self.request('stats', {'viewers': values})

    def fetch_mp3(self, ident, target):
        if not IDENTIFIER.fullmatch(ident):
            raise CloudError('Worker вернул неверный идентификатор MP3.')
        try:
            with self.request(f'drafts/{ident}/file', stream=True) as response:
                size = 0
                with target.open('wb') as output:
                    for chunk in response.iter_content(64 * 1024):
                        if self.stop.is_set():
                            raise CloudError('Синхронизация остановлена.')
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise CloudError('Размер MP3 превышает 20 МБ.', 422)
                        output.write(chunk)
        except requests.RequestException:
            raise CloudError('Загрузка MP3 из облачного бота прервалась. TwitchTune повторит попытку.') from None
        try:
            audio = MP3(target)
            duration = float(audio.info.length)
        except Exception:
            raise CloudError('Файл не удалось прочитать как MP3.', 422) from None
        if not math.isfinite(duration) or not 0 < duration <= MAX_TRACK_SECONDS:
            raise CloudError('Допустимая длительность MP3 — до 90 минут.', 422)
        artist = str(audio.tags.get('TPE1', ''))[:300] if audio.tags else ''
        track = str(audio.tags.get('TIT2', ''))[:300] if audio.tags else ''
        return dict(duration=duration, artist=artist, track=track)

    def temp_file(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(prefix='.telegram-', dir=self.folder)

    def validate_draft(self, ident):
        try:
            with self.temp_file() as folder:
                result = self.fetch_mp3(ident, Path(folder) / 'track.mp3')
        except CloudError as exc:
            if exc.status == 404:
                return
            if exc.status != 422:
                raise
            result = {'error': str(exc)}
        self.request(f'drafts/{ident}/validate', result)

    def process_redemptions(self, rewards):
        with self.store.lock:
            rows = self.store.db.execute('''SELECT event, finish FROM cloud_telegram_redemptions
                WHERE origin=? ORDER BY rowid LIMIT 20''', (self.origin,)).fetchall()
        for row in rows:
            if self.stop.is_set():
                return
            event = json.loads(row['event'])
            redemption = event['redemption']
            if row['finish']:
                finish = json.loads(row['finish'])
            else:
                finish = self.claim_redemption(event, rewards.get(event['reward']))
                if finish:
                    with self.store.lock, self.store.db:
                        self.store.db.execute('''UPDATE cloud_telegram_redemptions SET finish=?
                            WHERE origin=? AND redemption=?''',
                                              (json.dumps(finish, ensure_ascii=False), self.origin, redemption))
            if finish:
                ident = finish.pop('id')
                try:
                    self.request(f'drafts/{ident}/finish', finish)
                except CloudError as exc:
                    if exc.status != 409:
                        raise
                    self.emit('log', str(exc))
            with self.store.lock, self.store.db:
                self.store.db.execute('DELETE FROM cloud_telegram_redemptions WHERE origin=? AND redemption=?',
                                      (self.origin, redemption))

    def claim_redemption(self, event, reward):
        redemption = event['redemption']
        try:
            result = self.request('claim', {name: event[name] for name in ('code', 'twitch', 'reward', 'redemption')})
        except CloudError as exc:
            if exc.status != 422:
                raise
            self.emit('log', 'Заявка Telegram отклонена: ' + str(exc))
            return None
        if result.get('accepted'):
            return None
        order = result['order']
        ident = order['id']
        if not IDENTIFIER.fullmatch(ident):
            raise CloudError('Worker вернул неверный идентификатор MP3.')
        finish = dict(id=ident, redemption=redemption, state='accepted')
        if self.store.get_redemption(redemption):
            return finish
        if self.cancelled(redemption):
            return finish | {'state': 'cancelled'}
        if reward is None:
            return finish | {'state': 'failed', 'error': 'Награда больше не включена в TwitchTune.'}
        try:
            added = self.add_order(event, reward, order)
        except (ValueError, CloudError) as exc:
            if isinstance(exc, CloudError) and exc.status not in (404, 422):
                raise
            self.emit('log', 'Заявка Telegram отклонена: ' + str(exc))
            return finish | {'state': 'failed', 'error': str(exc)[:300]}
        if not added:
            return finish | {'state': 'cancelled'} if self.cancelled(redemption) else finish
        self.emit('added', added)
        return finish

    def cancelled(self, redemption):
        with self.store.lock:
            return bool(self.store.db.execute('SELECT 1 FROM deleted_redemptions WHERE redemption=?',
                                              (redemption,)).fetchone())

    def add_order(self, event, reward, order):
        if order.get('kind') == 'link':
            url = order.get('url')
            if not isinstance(url, str):
                raise CloudError('Worker вернул некорректную ссылку.', 422)
            try:
                ident = self.store.add(url, event['viewer'], event['redemption'], order['twitch'],
                                       max_duration=reward['limit'], reward_title=reward['title'],
                                       reward_id=reward['id'], reward_priority=event['priority'],
                                       viewer_login=event['login'])
            except ValueError as exc:
                raise CloudError(str(exc), 422) from None
            if ident:
                return ident
            return None
        ident = order['id']
        target = self.folder / (ident + '.mp3')
        with self.temp_file() as folder:
            partial = Path(folder) / 'track.mp3'
            verified = self.fetch_mp3(ident, partial)
            if verified['duration'] > reward['limit'] or not math.isclose(verified['duration'], order['duration']):
                raise ValueError('Длительность MP3 изменилась или превышает лимит награды.')
            with self.store.lock, self.store.db:
                if self.cancelled(event['redemption']) or self.store.get_redemption(event['redemption']):
                    return None
                partial.replace(target)
                try:
                    ident = self.store.add_telegram_mp3(
                        order | verified | {'path': str(target), 'cloud': True},
                        event['viewer'], event['redemption'], reward['limit'], reward['title'],
                        reward_id=reward['id'], reward_priority=event['priority'], viewer_login=event['login'])
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
                if not ident:
                    target.unlink(missing_ok=True)
                return ident
