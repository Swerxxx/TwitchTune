"""Read and verify song pages returned by cloud search."""
import re
import time
from urllib.parse import quote, unquote, urljoin, urlsplit

import requests

from lyrics import LyricsError, normalized, plain_text
from lyrics_sources import GeniusHTML, genius_title_variants

DOMAINS = {'genius.com': 'Genius', 'rerura.com': 'ReRuRa'}
TITLE_SUFFIX = re.compile(r'\s*(?:\|\s*(?:Genius|ReRuRa)(?:\s+Lyrics)?|[-–—]\s*текст песни)\s*$', re.I)
LYRICS_SUFFIX = re.compile(r'\s+(?:lyrics|текст песни)\s*$', re.I)


def lyric_page(value):
    if not isinstance(value, str) or not value or len(value) > 1600:
        return None
    try:
        parts = urlsplit(value)
        host = (parts.hostname or '').removeprefix('www.')
        if (host not in DOMAINS or parts.scheme != 'https' or parts.username is not None
                or parts.password is not None or parts.port not in (None, 443)):
            return None
    except ValueError:
        return None
    if re.search(r'%2f|%5c', parts.path, re.I):
        return None
    path = unquote(parts.path).rstrip('/')
    slug = r'[^/\s?#\\\x00-\x1f]{1,320}'
    pattern = '/' + slug + '-lyrics' if host == 'genius.com' else r'/[a-z][a-z-]{1,24}/' + slug + r'-\d{1,12}'
    if re.fullmatch(pattern, path):
        return DOMAINS[host], 'https://' + host + quote(path, safe='/-._~')
    return None


def lookup_title(title):
    # Uploaders sometimes append featured users after the song name.
    return re.split(r'\s+\+\s+', title, maxsplit=1)[0].strip()


def match_heading(heading, artist, title, source):
    if not isinstance(heading, str):
        return None
    heading = TITLE_SUFFIX.sub('', heading[:450]).strip()
    heading = re.sub(r'^текст песни\s+', '', heading, flags=re.I)
    heading = LYRICS_SUFFIX.sub('', heading)
    parts = re.split(r'\s+[–—-]\s+', heading)
    wanted = {normalized(title), normalized(lookup_title(title))}
    joining = {'and', 'feat', 'ft', 'featuring', 'with', 'и'}
    expected_credits = set(normalized(artist).split()) - joining
    # Try each separator so names such as Artist – Volume – Track stay intact.
    for index in range(1, len(parts)):
        first, rest = ' — '.join(parts[:index]), ' — '.join(parts[index:])
        pairs = ((first, rest),) if source == 'Genius' else ((first, rest), (rest, first))
        for performer, track in pairs:
            track = LYRICS_SUFFIX.sub('', track)
            titles = set(genius_title_variants(track)) if source == 'Genius' else {normalized(track)}
            credits = set(normalized(performer).split()) - joining
            if credits and wanted & titles and (not artist or expected_credits == credits):
                return performer.strip(), track.strip()
    return None


class LyricsPageHTML(GeniusHTML):
    RERURA_FIELDS = {'lyrics', 'lyric', 'lyric-text', 'lyrics-text', 'song-text',
                     'song-lyrics', 'songtext', 'lyrics-content', 'text-pesni'}

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.headings = []
        self.heading = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'meta' and values.get('property') in ('og:title', 'twitter:title'):
            if values.get('content'):
                self.headings.append(values['content'])
        if tag in ('title', 'h1'):
            self.heading = []
        if self.source == 'ReRuRa':
            fields = ((values.get('class') or '') + ' ' + (values.get('id') or '')).lower().split()
            if self.RERURA_FIELDS.intersection(fields) or values.get('itemprop') == 'lyrics':
                attrs = [*attrs, ('data-lyrics-container', 'true')]
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in ('title', 'h1') and self.heading is not None:
            self.headings.append(''.join(self.heading))
            self.heading = None
        super().handle_endtag(tag)

    def handle_data(self, text):
        if self.heading is not None:
            self.heading.append(text)
        super().handle_data(text)


def verified_record(source, url, metadata, lyrics='', *, provider):
    artist, title = metadata
    return dict(id=url, source=source, sourceUrl=url, artistName=artist, trackName=title, duration=0,
                plainLyrics=lyrics, linkOnly=not lyrics, searchProvider=provider)


def read_lyric_page(source, url, artist, title, *, provider, cancelled):
    deadline = time.monotonic() + 8
    try:
        for _ in range(2):
            if cancelled():
                return None
            with requests.get(url, stream=True, allow_redirects=False, timeout=(2.5, 4),
                              headers={'User-Agent': 'TwitchTune lyrics reader', 'Accept': 'text/html'}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    try:
                        destination = lyric_page(urljoin(url, response.headers.get('Location', '')))
                    except ValueError:
                        return None
                    if not destination or destination[0] != source or destination[1] == url:
                        return None
                    url = destination[1]
                    continue
                if response.status_code in (401, 403, 429, 503):
                    raise LyricsError(f'{source} ограничил чтение страницы.')
                if response.status_code != 200:
                    return None
                payload = bytearray()
                for block in response.iter_content(64 * 1024):
                    if cancelled():
                        return None
                    payload.extend(block)
                    if len(payload) > 3_000_000 or time.monotonic() > deadline:
                        raise LyricsError(f'{source} не отдал страницу вовремя.')
                break
        else:
            return None
    except requests.RequestException:
        raise LyricsError(f'{source} недоступен.') from None
    parser = LyricsPageHTML(source)
    html = payload.decode('utf-8', errors='replace')
    if source == 'ReRuRa' and re.search(r'click if you are human|нажмите, если вы человек', html[:30000], re.I):
        raise LyricsError('ReRuRa просит пройти проверку в браузере.')
    parser.feed(html)
    metadata = next((match for label in parser.headings if (match := match_heading(label, artist, title, source))), None)
    if metadata:
        return verified_record(source, url, metadata, plain_text({'plainLyrics': parser.text()}), provider=provider)
    return None
