from io import BytesIO
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mutagen.mp3 import MP3
from requests import Response

from core import QueueStore
from telegram_cloud import CloudError, CloudTelegram, cloud_origin
from telegram_support import TelegramError


FIXTURE = Path(__file__).parent / 'fixtures' / 'silence-6s.mp3'


class CloudTelegramTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / 'tracks'
        self.store = QueueStore(Path(temp.name) / 'queue.sqlite3')
        self.addCleanup(self.store.db.close)
        self.emit = Mock()
        self.bot = CloudTelegram('https://example.workers.dev', 'x' * 43, self.store, self.folder,
                                 self.emit, lambda: ('client123', '1', [('reward', 10, 'MP3')]))
        self.addCleanup(self.bot.http.close)
        self.ident = 'a' * 32
        self.order = {'id': self.ident, 'code': 'TT-AAAAAAAA', 'twitch': '20', 'title': 'Заявка', 'lyrics': 'Текст'}
        self.event = {'id': 'redemption', 'user_id': '20', 'user_login': 'viewer',
                      'user_name': 'Viewer', 'reward': {'id': 'reward'}}

    def stub_worker(self, route, body=None, stream=False):
        if route == 'sync':
            return {'viewers': [], 'drafts': []}
        if route == 'claim':
            return {'order': self.order | {'duration': self.duration}}
        if route.endswith('/file'):
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock()
            response.iter_content.return_value = [FIXTURE.read_bytes()]
            return response
        if route.endswith('/finish'):
            self.finishes.append(body)
            if len(self.finishes) == 1:
                raise CloudError('Temporary error', 503)
            return {}
        self.fail(f'Unexpected endpoint {route}')

    def test_existing_redemption_is_not_added_again_after_ack_timeout(self):
        self.duration = MP3(FIXTURE).info.length
        self.finishes = []
        self.bot.accept_reward(self.event, self.order['code'], reward_priority=True)
        self.bot.accept_reward(self.event, self.order['code'], reward_priority=True)
        with patch.object(self.bot, 'request', side_effect=self.stub_worker) as request:
            with self.assertRaises(CloudError):
                self.bot.sync()
            self.bot.sync()
            self.assertEqual(sum(call.args[0].endswith('/file') for call in request.call_args_list), 1)
        row = self.store.get_redemption('redemption')
        self.assertEqual(row['status'], 'Готово')
        self.assertEqual(row['viewer_key'], 'twitch:20')
        self.assertEqual(row['submitted_lyrics'], 'Текст')
        self.assertTrue(row['reward_priority'])
        self.assertEqual(Path(row['path']).read_bytes(), FIXTURE.read_bytes())
        self.assertEqual(self.finishes, [{'redemption': 'redemption', 'state': 'accepted'}] * 2)
        self.emit.assert_called_once_with('added', self.ident)

    def test_cancellation_before_import_does_not_download(self):
        self.duration = 6.0
        self.finishes = []
        self.bot.accept_reward(self.event, self.order['code'])
        self.store.cancel_redemption('redemption')
        with patch.object(self.bot, 'request', side_effect=self.stub_worker) as request:
            with self.assertRaises(CloudError):
                self.bot.sync()
            self.bot.sync()
            self.assertFalse(any(call.args[0].endswith('/file') for call in request.call_args_list))
        self.assertIsNone(self.store.get_redemption('redemption'))
        self.assertEqual(self.finishes[0]['state'], 'cancelled')

    def test_link_claim_enters_normal_queue_with_reward_duration_limit(self):
        order = self.order | {'kind': 'link', 'url': 'https://music.yandex.ru/album/12/track/34'}
        reward = {'id': 'reward', 'limit': 420, 'title': 'До 7 минут'}
        ident = self.bot.add_order(self.event | {'redemption': 'link-redemption', 'priority': True,
                                               'viewer': 'Viewer', 'login': 'viewer'}, reward, order)
        row = self.store.get(ident)
        self.assertEqual(row['url'], order['url'])
        self.assertEqual(row['source'], 'Яндекс Музыка')
        self.assertEqual(row['max_duration'], 420)
        self.assertEqual(row['viewer_key'], 'twitch:20')
        self.assertEqual(row['reward_id'], 'reward')

    def test_mp3_download_uses_direct_worker_connection_and_refuses_redirect(self):
        route = f'https://example.workers.dev/v1/drafts/{self.ident}/file'
        target = self.folder.parent / 'track.mp3'

        def direct_response(request, **options):
            self.assertEqual((request.method, request.url), ('GET', route))
            self.assertEqual(request.headers['Authorization'], 'Bearer ' + 'x' * 43)
            self.assertFalse(options['proxies'])
            self.assertTrue(options['verify'])
            response = Response()
            response.status_code = 200
            response.raw = BytesIO(FIXTURE.read_bytes())
            response.url = request.url
            response.request = request
            return response

        adapter = self.bot.http.get_adapter(route)
        with patch.dict(os.environ, {'HTTPS_PROXY': 'http://127.0.0.1:1', 'NO_PROXY': ''}), \
                patch.object(adapter, 'send', side_effect=direct_response) as send:
            duration = self.bot.fetch_mp3(self.ident, target)['duration']
            self.assertEqual(duration, MP3(FIXTURE).info.length)
            send.assert_called_once()
        self.assertEqual(target.read_bytes(), FIXTURE.read_bytes())

        def redirect(request, **options):
            response = direct_response(request, **options)
            response.status_code = 302
            response.headers['Location'] = 'https://api.telegram.org/file/example.mp3'
            return response

        with patch.object(adapter, 'send', side_effect=redirect) as send:
            with self.assertRaises(CloudError) as error:
                self.bot.fetch_mp3(self.ident, target)
            self.assertEqual(error.exception.status, 302)
            send.assert_called_once()

    def test_requires_https_origin_without_credentials_or_path(self):
        self.assertEqual(cloud_origin('https://Example.workers.dev/'), 'https://example.workers.dev')
        for value in ('http://example.workers.dev', 'https://x@example.workers.dev', 'https://example.workers.dev/v1'):
            with self.subTest(value=value), self.assertRaises(TelegramError):
                cloud_origin(value)
