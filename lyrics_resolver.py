"""Source fallback and shared bounded cache for automatic and manual lyrics lookup."""
import threading
import time
import json
from collections import OrderedDict
from lyrics import LyricsError,exact_match,normalized,song_query,plain_text
from lyrics_cloud import CloudLyrics, get_key, SERVICES
from lyrics_reference import resolve_lyrics_reference
from lyrics_sources import GeniusProvider,YandexLyricsProvider,LyricsOvhProvider


class LyricsResolver:
    def __init__(self,lrclib,settings=lambda:{},store=None):
        self.lrclib=lrclib;self.settings=settings
        self.genius=GeniusProvider();self.yandex=YandexLyricsProvider();self.ovh=LyricsOvhProvider();self.store=store
        self.cache=OrderedDict();self.lock=threading.Lock()
        self.cloud = CloudLyrics()
    def search(self,artist,title,duration=0,*,row=None,force=False,cloud_only=False,cancelled=lambda:False):
        row = row or {}
        title = title.strip()
        if cancelled():return []
        reference = title if title.lower().startswith(('http://', 'https://')) else (row.get('url', '') if not title else '')
        if reference.lower().startswith(('http://', 'https://')):
            row = resolve_lyrics_reference(reference, row, self.settings(), cancelled)
            if cancelled():return []
            artist, title = song_query(row)
            duration = row.get('duration') or 0
        else:
            artist, title = song_query({'artist': artist, 'title': title} if not artist else {'artist': artist, 'track': title})
        if not title:raise LyricsError('Укажи название песни или вставь ссылку на трек.')
        key=(row.get('url','') if not artist else '',normalized(artist),normalized(title),round(duration or 0))
        try:saved=self.store.lyrics_cache_read(json.dumps(key,ensure_ascii=False)) if self.store else []
        except Exception:saved=[]
        if saved and not force and not cloud_only:return [dict(record,cachedCopy=True) for record in saved]
        while not self.lock.acquire(timeout=.1):
            if cancelled():return []
        try:
            if cancelled():return []
            if cloud_only:
                if not any(get_key(provider) for provider in SERVICES):
                    raise LyricsError('Добавь API-ключ в «Настройки → Поиск текстов через API».')
                results = self.search_cloud(artist, title, duration, cancelled)
                if any(plain_text(record) and not record.get('needsSelection') for record in results):
                    return self.remember(key, results)
                return results
            cached=self.cache.get(key)
            if not force and cached and cached[0]>time.monotonic():
                self.cache.move_to_end(key)
                if cached[2]:raise LyricsError(cached[2])
                return cached[1]
            errors=[];candidates=[]
            query_matches=tuple(map(normalized,(artist,title)))==tuple(map(normalized,song_query(row)))
            if row.get('source')=='Яндекс Музыка' and query_matches:
                try:
                    result=self.yandex.search(row,self.settings(),cancelled=cancelled)
                    if cancelled():return []
                    if result:return self.remember(key,result)
                except Exception:errors.append('Яндекс Музыка недоступен')
            if cancelled():return []
            try:
                candidates=self.lrclib.search(artist,title,duration,force=force,cancelled=cancelled)
                if cancelled():return []
                if any(plain_text(x) and (exact_match(x,artist,title,duration) or (not artist and normalized(x['trackName'])==normalized(title))) for x in candidates):
                    return self.remember(key,candidates)
            except Exception:errors.append('LRCLIB недоступен')
            if cancelled():return []
            try:
                result=self.ovh.search(artist,title,duration,cancelled=cancelled)
                if cancelled():return []
                if result:return self.remember(key,result+candidates)
            except Exception:errors.append('Lyrics.ovh недоступен')
            if cancelled():return []
            try:
                result=self.genius.search(artist,title,duration,cancelled=cancelled)
                if cancelled():return []
                if result and any(exact_match(hit, artist, title, duration) for hit in result):
                    return self.remember(key,result+candidates)
                if result:
                    candidates = result + candidates
            except Exception:errors.append('Genius недоступен')
            if cancelled():return []
            cloud, issues = self.cloud.search(artist, title, find_native=lambda a, t: self.refined(a, t, duration, cancelled),
                                              cancelled=cancelled)
            if cancelled():return []
            if cloud:
                persist = any(plain_text(record) and not record.get('needsSelection') for record in cloud)
                if not any(plain_text(record) for record in cloud):
                    if saved:
                        return [dict(record, cachedCopy=True) for record in saved] + cloud
                    if any(plain_text(record) for record in candidates):
                        return self.remember(key, candidates + cloud)
                return self.remember(key, cloud + candidates, persist=persist)

            if any(plain_text(record) for record in candidates):return self.remember(key,candidates)
            if saved:return [dict(record,cachedCopy=True) for record in saved]
            if candidates:return self.remember(key,candidates)
            message = 'Текст не найден.'
            if errors:
                message += ' Недоступны: ' + ', '.join(errors) + '.'
            if issues:
                message += ' ' + ' '.join(issues)
            if not errors and not issues:
                message = ''
            self.remember(key,[],message)
            if message:raise LyricsError(message)
            return []
        finally:self.lock.release()
    def refined(self, artist, title, duration, cancelled):
        for provider in (self.lrclib, self.genius, self.ovh):
            if cancelled():
                return []
            try:
                records = provider.search(artist, title, duration, cancelled=cancelled)
            except Exception:
                continue
            hits = [record for record in records if plain_text(record) and (
                exact_match(record, artist, title, duration) if artist else normalized(record['trackName']) == normalized(title))]
            if hits:
                return hits
        return []

    def search_cloud(self, artist, title, duration, cancelled):
        rows, errors = self.cloud.search(artist, title, find_native=lambda a, t: self.refined(a, t, duration, cancelled),
                                         cancelled=cancelled)
        if not rows and errors and not cancelled():
            raise LyricsError(' '.join(errors))
        return rows

    def remember(self,key,results,error='', *, persist=True):
        verified = [record for record in results if plain_text(record) and not record.get('needsSelection')]
        if persist and self.store and verified:
            try:self.store.lyrics_cache_write(json.dumps(key,ensure_ascii=False),verified)
            except Exception:pass
        self.cache[key]=(time.monotonic()+(28800 if results else 30),results,error)
        self.cache.move_to_end(key)
        while len(self.cache)>100:self.cache.popitem(last=False)
        return results
