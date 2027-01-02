"""Read-only widget projection and precise rating targets for TwitchTune."""
from dataclasses import dataclass
from pathlib import Path
from PySide6.QtMultimedia import QMediaPlayer
from ratings import CRITERIA, details, review_mode, slider_scores, calculate

PENDING = {'Ожидает загрузки','Загрузка','Поиск записи','Поиск замены','Загрузка альбома'}


@dataclass(frozen=True)
class RatingTarget:
    parent_id: str
    track_id: str


@dataclass(frozen=True)
class Track:
    ident: str = ''
    title: str = 'Ничего не играет'
    viewer: str = ''
    duration: int = 0  # milliseconds
    position: int = 0
    playing: bool = False
    state: str = ''


@dataclass(frozen=True)
class OverlayState:
    current: Track
    upcoming: tuple
    rating: RatingTarget | None


def media_track(row, parent=None, *, duration=0, position=0, playing=False, state=''):
    parent = parent or row
    if not row:
        return Track()
    ms = max(0, int(duration or float(row.get('duration') or 0) * 1000))
    return Track(str(row['id']),str(row.get('title') or 'Без названия'),
                 str(parent.get('viewer') or 'Вручную'),ms,max(0,min(int(position),ms)) if ms else max(0,int(position)),
                 bool(playing),state)


def projected_upcoming(store, current_id=None, album_child_id=None):
    """Match next_track: paid loading blocks; ordinary loading is skipped until ready.
 Bottle-neck requests are shown as waiting, not falsely reported ready.
 Album children play consecutively before the next request.
    """
    upcoming, delayed = [], []
    parent = store.get(current_id) if current_id else None
    if parent and parent.get('source') == 'Альбом' and album_child_id:
        tracks = store.album_tracks(parent['album_id'])
        index = next((i for i,row in enumerate(tracks) if row['id'] == album_child_id),len(tracks))
        for row in tracks[index+1:]:
            upcoming.append(media_track(row,parent,state='Альбом'))
    for row in store.rows():
        if row['id']==current_id:
            continue
        status=row['status']
        if row.get('donation_priority') and status in PENDING:
            upcoming.append(media_track(row,state='Донат · ждём'))
        elif status=='Готово' and row.get('path') and Path(row['path']).is_file():
            upcoming.append(media_track(row,state='Готов'))
        elif status in PENDING:
            delayed.append(media_track(row,state='Загрузка'))
    return tuple((upcoming+delayed)[:3])


def capture(owner, previous_rating=None):
    store=owner.store
    parent_id=getattr(owner,'current',None)
    parent=store.get(parent_id) if parent_id else None
    child_id=getattr(owner,'album_track_id',None)
    row=store.get(child_id) if parent and child_id and parent.get('source')=='Альбом' else parent
    if row and parent:
        if row['id'] != parent['id'] and (row.get('album_id') != parent.get('album_id') or not row.get('album_position')):
            row=None
    current=media_track(row,parent,duration=owner.player.duration() if row else 0,
                        position=owner.player.position() if row else 0,
                        playing=bool(row and owner.player.playbackState()==QMediaPlayer.PlayingState)) if row else Track()
    target=RatingTarget(parent['id'],row['id']) if row and parent else previous_rating
    if target and not target_row(store,target):
        target=None
    return OverlayState(current,projected_upcoming(store,parent_id,child_id),target)


def target_row(store,target):
    if not target:
        return None
    parent=store.get(target.parent_id)
    row=store.get(target.track_id)
    if not parent or not row:
        return None
    if parent['id']==row['id']:
        # Never accidentally save an album parent instead of its playing child.
        return row if row.get('source')!='Альбом' and not row.get('album_position') else None
    if (parent.get('source')=='Альбом' and parent.get('album_id')==row.get('album_id') and row.get('album_position',0)>0):
        return row
    return None


def rating_fields(row):
    saved=details(row) if row else None
    mode=review_mode(saved)
    if mode!='track':
        return {},True,False
    values=slider_scores(saved)
    enabled=saved['text_enabled'] if saved else bool(not row or row.get('submitted_lyrics')!='')
    return {key: values.get(key) for key,_ in CRITERIA},enabled,True


def rating_total(values,text_enabled):
    try:
        return calculate(values,text_enabled)
    except ValueError:
        return None
