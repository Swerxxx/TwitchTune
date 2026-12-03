"""Resolve a supported music permalink to its track metadata for lyrics lookup."""
import re
from urllib.parse import parse_qs, urlsplit

from core import parse_link
from lyrics import LyricsError, song_query
from source_metadata import yandex_metadata
from spotify_support import spotify_search_metadata


def youtube_id(url):
    parsed = urlsplit(url)
    parts = parsed.path.strip('/').split('/')
    if parsed.hostname == 'youtu.be' and len(parts) == 1:
        ident = parts[0]
    elif parsed.path == '/watch':
        ids = parse_qs(parsed.query).get('v', [])
        ident = ids[0] if len(ids) == 1 else ''
    else:
        ident = parts[1] if len(parts) == 2 and parts[0] in ('shorts', 'live', 'embed') else ''
    return ident if re.fullmatch(r'[A-Za-z0-9_-]{11}', ident) else ''


def metadata_for(source, url, settings, cancelled):
    if source == 'Spotify':
        return spotify_search_metadata(url)
    if source == 'Яндекс Музыка':
        return yandex_metadata(url)
    if source == 'SoundCloud':
        from media import soundcloud_info
        from soundcloud_text import soundcloud_artist
        info = soundcloud_info(url, cancelled)
        return dict(info, artist=soundcloud_artist(info))

    from media import options, YoutubeDL
    opts = options()
    opts.update(skip_download=True, socket_timeout=5, retries=0, extractor_retries=0)
    if source == 'YouTube':
        ident = youtube_id(url)
        if not ident:
            raise LyricsError('Нужна ссылка на одно видео YouTube.')
        with YoutubeDL(opts) as ydl:
            return ydl.extract_info('https://www.youtube.com/watch?v=' + ident, download=False, ie_key='Youtube')
    if source == 'VK':
        from vk_audio import extract_vk_audio, vk_audio_url, VKAudioError
        permalink = vk_audio_url(url)
        if not permalink:
            raise LyricsError('Нужна ссылка на одну аудиозапись ВКонтакте.')
        metadata = {}
        # The extractor confirms the track ID before notifying. Stop there;
        # lyrics lookup only needs the artist/title, including for unavailable audio.
        with YoutubeDL(opts, auto_init=False) as ydl:
            try:
                extract_vk_audio(ydl, permalink, download=False, metadata_notice=metadata.update,
                                 cancelled=lambda: cancelled() or bool(metadata), settings=settings)
            except VKAudioError:
                if not metadata:
                    raise
        return metadata
    return {}


def resolve_lyrics_reference(value, row, settings, cancelled):
    if cancelled():
        return {}
    try:
        url, source = parse_link(value)
    except ValueError as exc:
        raise LyricsError(str(exc)) from None
    if row.get('url') == url and (artist_title := song_query(row))[1]:
        return dict(row, artist=artist_title[0], track=artist_title[1])
    try:
        info = metadata_for(source, url, settings, cancelled)
    except Exception:
        if cancelled():
            return {}
        raise LyricsError(f'{source} не вернул данные трека. Введи исполнителя и название вручную.') from None
    if cancelled():
        return {}
    if not isinstance(info, dict) or info.get('_type') in ('playlist', 'multi_video') or 'entries' in info:
        raise LyricsError('Нужна ссылка на отдельную песню.')
    artist, title = song_query(info)
    if not title:
        raise LyricsError(f'{source} не вернул название. Введи исполнителя и название вручную.')
    duration = info.get('duration')
    duration = duration if isinstance(duration, (float, int)) and 0 < duration <= 86_400 else 0
    return dict(url=url, source=source, artist=artist, track=title, duration=duration)
