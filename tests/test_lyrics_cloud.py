"""Offline API and song-page fixtures for cloud lyrics lookup."""
import json
import unittest
from unittest.mock import Mock, patch

import requests

from lyrics import LyricsError
from lyrics_cloud import CloudError, CloudLyrics, gemini_query, search_index, save_key
from lyrics_reference import resolve_lyrics_reference
from lyrics_resolver import LyricsResolver
from lyrics_web_pages import lyric_page, match_heading, read_lyric_page

KEY = 'dummy-key-for-tests-only'
GENIUS = 'https://genius.com/Test-artist-test-song-lyrics'
RERURA = 'https://rerura.com/russian/test-artist-test-song-123'
ARTIST, TITLE = 'Test Artist', 'Test Song'
TEXT = 'Тестовая строка\nЕщё одна тестовая строка'


def response(data, status=200, headers=None):
    if not isinstance(data, str):
        data = json.dumps(data)
    outcome = Mock(status_code=status, headers=headers or {})
    outcome.iter_content.return_value = [data.encode()]
    return Mock(__enter__=Mock(return_value=outcome), __exit__=Mock(return_value=False))


def page(artist=ARTIST, track=TITLE, *, rerura=False):
    heading = f'{artist} — {track}' if rerura else f'{artist} – {track} Lyrics | Genius'
    lyrics = 'class="song-lyrics"' if rerura else 'data-lyrics-container="true"'
    return f'<meta property="og:title" content="{heading}"><div {lyrics}>{TEXT.replace(chr(10), "<br>")}</div>'


class CloudLyricsTests(unittest.TestCase):
    def setUp(self):
        no_keys = patch('lyrics_cloud.get_key', return_value='')
        self.key = no_keys.start()
        self.addCleanup(no_keys.stop)
        self.cloud = CloudLyrics()
        self.native = Mock(return_value=[])
        self.cancelled = lambda: False

    def lookup(self, title=TITLE):
        return self.cloud.search(ARTIST, title, find_native=self.native, cancelled=self.cancelled)

    def test_serper_requests_scoped_results_and_filters_hosts(self):
        rows = {'organic': [
            {'link': 'https://localhost/Test-song-lyrics', 'title': 'Test Artist – Test Song Lyrics'},
            {'link': GENIUS + '?tracking=abc', 'title': 'Test Artist – Test Song Lyrics | Genius'},
        ]}
        with patch('lyrics_cloud.requests.post', return_value=response(rows)) as post:
            self.assertEqual(search_index('serper', KEY, ARTIST, TITLE, self.cancelled),
                             [('Genius', GENIUS, (ARTIST, TITLE), 'Serper')])
        self.assertIn('site:genius.com', post.call_args.kwargs['json']['q'])
        self.assertEqual(post.call_args.kwargs['headers']['X-API-KEY'], KEY)
        self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_tavily_reads_only_matching_site_text_not_index_snippet(self):
        self.key.side_effect = lambda name: KEY if name == 'tavily' else ''
        rows = {'results': [{'url': RERURA, 'title': 'Test Artist — Test Song — текст песни', 'content': 'Fake text'}]}
        with patch('lyrics_cloud.requests.post', return_value=response(rows)) as post, \
                patch('lyrics_web_pages.requests.get', return_value=response(page(rerura=True))) as get:
            records, errors = self.lookup()
        self.assertEqual(errors, [])
        self.assertEqual(records[0]['plainLyrics'], TEXT)
        self.assertEqual(records[0]['searchProvider'], 'Tavily')
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer ' + KEY)
        self.assertEqual(post.call_args.kwargs['json']['include_domains'], ['genius.com', 'rerura.com'])
        self.assertTrue(all(KEY not in str(arg) for arg in get.call_args.args + tuple(get.call_args.kwargs.values())))

    def test_page_that_disagrees_with_index_is_discarded(self):
        self.key.side_effect = lambda name: KEY if name == 'serper' else ''
        rows = {'organic': [{'link': GENIUS, 'title': 'Test Artist – Test Song Lyrics'}]}
        with patch('lyrics_cloud.requests.post', return_value=response(rows)), \
                patch('lyrics_web_pages.requests.get', return_value=response(page(track=TITLE + ' (Remix)'))):
            self.assertEqual(self.lookup(), ([], []))

    def test_index_link_remains_available_if_genius_blocks_access(self):
        self.key.side_effect = lambda name: KEY if name == 'serper' else ''
        rows = {'organic': [
            {'link': GENIUS, 'title': 'Test Artist – Test Song Lyrics'},
            {'link': 'https://genius.com/Wrong-song-lyrics', 'title': 'Other Artist – Test Song Lyrics'},
        ]}
        with patch('lyrics_cloud.requests.post', return_value=response(rows)), \
                patch('lyrics_web_pages.requests.get', return_value=response('', 403)):
            records, errors = self.lookup()
        self.assertEqual(errors, [])
        self.assertEqual([row['sourceUrl'] for row in records], [GENIUS])
        self.assertTrue(records[0]['linkOnly'])
        self.assertFalse(records[0]['plainLyrics'])

    def test_failed_serper_does_not_prevent_tavily_and_is_throttled(self):
        self.key.side_effect = lambda name: '' if name == 'gemini' else KEY
        rows = {'results': [{'url': RERURA, 'title': 'Test Artist — Test Song — текст песни'}]}

        def reply(url, **_):
            return response({}, 429) if url.endswith('serper.dev/search') else response(rows)

        with patch('lyrics_cloud.requests.post', side_effect=reply) as post, \
                patch('lyrics_web_pages.requests.get', return_value=response(page(rerura=True))):
            for _ in range(2):
                records, errors = self.lookup()
                self.assertEqual(records[0]['plainLyrics'], TEXT)
                self.assertIn('квоту', errors[0])
            self.assertEqual(sum('serper.dev' in call.args[0] for call in post.call_args_list), 1)

    def test_gemini_only_refines_query_and_requires_selection(self):
        self.key.side_effect = lambda name: KEY if name == 'gemini' else ''
        self.native.return_value = [dict(artistName=ARTIST, trackName=TITLE, plainLyrics=TEXT, source='LRCLIB')]
        answer = {'candidates': [{'content': {'parts': [{'text': json.dumps({'artist': ARTIST, 'title': TITLE})}]}}]}
        with patch('lyrics_cloud.requests.post', return_value=response(answer)) as post:
            records, errors = self.lookup(TITLE + ' upload by test https://example.com/song?signature=private')
        self.native.assert_called_once_with(ARTIST, TITLE)
        self.assertEqual(errors, [])
        self.assertTrue(records[0]['needsSelection'])
        self.assertEqual(records[0]['plainLyrics'], TEXT)
        self.assertNotIn('private', str(post.call_args.kwargs['json']))
        self.assertNotIn('tools', post.call_args.kwargs['json'])

    def test_gemini_cannot_change_version_or_supply_urls(self):
        for invalid in (TITLE + ' (Acoustic)', 'https://genius.com/a-lyrics'):
            answer = {'candidates': [{'content': {'parts': [{'text': json.dumps({'artist': ARTIST, 'title': invalid})}]}}]}
            with patch('lyrics_cloud.requests.post', return_value=response(answer)):
                self.assertIsNone(gemini_query(KEY, ARTIST, TITLE + ' (Live)', self.cancelled))

    def test_safe_failure_and_cancellation(self):
        with patch('lyrics_cloud.requests.post', side_effect=requests.ConnectionError('secret token ' + KEY)):
            with self.assertRaises(CloudError) as error:
                search_index('serper', KEY, ARTIST, TITLE, self.cancelled)
            self.assertNotIn(KEY, str(error.exception))
        self.cancelled = lambda: True
        self.key.return_value = KEY
        with patch('lyrics_cloud.requests.post') as post:
            self.assertEqual(self.lookup(), ([], []))
            post.assert_not_called()

    def test_key_uses_existing_fork_keyring_namespace(self):
        with patch('lyrics_cloud.keyring.set_password') as setter:
            save_key('gemini', KEY)
            setter.assert_called_once_with('TwitchTune.Gemini', 'lyric-search', KEY)
            with self.assertRaises(LyricsError):
                save_key('gemini', 'unsafe\nkey')
            setter.assert_called_once()

    def test_lyric_link_validation_and_redirect(self):
        for url in ('https://genius.com.evil.test/song-lyrics', 'https://genius.com:87/song-lyrics',
                    'https://fake@genius.com/song-lyrics', 'https://genius.com/a%2fb-lyrics'):
            self.assertIsNone(lyric_page(url))
        with patch('lyrics_web_pages.requests.get', return_value=response('', 302, {'Location': 'https://example.net/private'})) as get:
            self.assertIsNone(read_lyric_page('Genius', GENIUS, ARTIST, TITLE, provider='Serper', cancelled=self.cancelled))
            get.assert_called_once()
        self.assertIsNone(match_heading('Test Artist – Test Song 2 Lyrics', ARTIST, TITLE, 'Genius'))
        self.assertEqual(match_heading('Two & One – Test Song Lyrics', 'One, Two', TITLE, 'Genius'),
                         ('Two & One', TITLE))


class LyricsReferenceTests(unittest.TestCase):
    def test_existing_request_metadata_is_used_without_fetch(self):
        url = 'https://youtu.be/ABCDEFGHIJK'
        with patch('lyrics_reference.metadata_for') as metadata:
            result = resolve_lyrics_reference(url, {'url': url, 'title': 'Test Artist — Test Song'}, {}, lambda: False)
        metadata.assert_not_called()
        self.assertEqual((result['artist'], result['track']), (ARTIST, TITLE))

    def test_manual_link_replaces_player_metadata_and_duration(self):
        url = 'https://open.spotify.com/track/TEST01'
        base = Mock()
        base.search.return_value = [dict(artistName=ARTIST, trackName=TITLE, plainLyrics=TEXT)]
        resolver = LyricsResolver(base)
        with patch('lyrics_reference.spotify_search_metadata', return_value={'artist': ARTIST, 'track': TITLE, 'duration': 93}):
            results = resolver.search('Playing Artist', url, 340, row={'url': 'https://youtu.be/ABCDEFGHIJK'})
        base.search.assert_called_once()
        self.assertEqual(base.search.call_args.args, (ARTIST, TITLE, 93))
        self.assertEqual(results[0]['plainLyrics'], TEXT)

    def test_unsupported_playlist_cannot_trigger_fetch(self):
        with patch('lyrics_reference.metadata_for') as metadata:
            for url in ('https://example.com/track/1', 'https://music.yandex.ru/album/1'):
                with self.assertRaises(LyricsError):
                    resolve_lyrics_reference(url, {}, {}, lambda: False)
            metadata.assert_not_called()
