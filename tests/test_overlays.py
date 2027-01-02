import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from PySide6.QtCore import QPoint,QRect,QSize,Qt
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication,QWidget
from core import QueueStore
from ratings import CRITERIA
from overlay_model import capture,projected_upcoming,RatingTarget,target_row,rating_total
from overlay_settings import OverlayManager,OverlaySettings,defaults,load,write,placement,clamp_position
from overlay_widgets import PALETTES,CurrentWidget,QueueWidget,RatingWidget

class Player:
    def __init__(self):self.ms=0;self.total=90000;self.state=QMediaPlayer.PlayingState
    def duration(self):return self.total
    def position(self):return self.ms
    def playbackState(self):return self.state

class Owner(QWidget):
    def __init__(self,store):
        super().__init__()
        self.store=store;self.player=Player();self.current=None;self.album_track_id=None;self.smoke_test=True
    def selected(self):return None
    def load_rating(self):pass
    def persist_rating(self,row,scores,enabled,comment,mode):
        return self.store.rate_criteria(row['id'],scores,enabled,comment,mode=mode)

class OverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=QueueStore(':memory:');self.owner=Owner(self.store);self.manager=OverlayManager(self.owner,self.root)
    def tearDown(self):
        self.manager.shutdown();self.owner.close();self.owner.deleteLater();self.app.processEvents()
        self.store.db.close();self.temp.cleanup()
    def ready(self,num,title,viewer='Viewer'):
        ident=self.store.add('https://youtu.be/'+str(num).zfill(11),viewer)
        p=self.root/(ident+'.wav');p.write_bytes(b'local-placeholder')
        self.store.update(ident,title=title,path=str(p),duration=90,status='Готово')
        return ident
    def enabled(self):
        c=defaults()
        for row in c['widgets'].values():row.update(enabled=True,hotkey='')
        c['master']=''
        self.manager.apply(c)
    def test_selected_player_progress_pause_seek_empty_and_long_title(self):
        a=self.ready(1,'Длинное название '*80)
        b=self.ready(2,'Следующий','Other')
        self.store.update(a,status='Играет');self.owner.current=a;self.owner.player.ms=42000
        state=capture(self.owner)
        self.assertEqual(state.current.ident,a);self.assertEqual(state.current.viewer,'Viewer')
        self.assertEqual((state.current.position,state.current.duration,state.current.playing),(42000,90000,True))
        self.assertEqual([x.ident for x in state.upcoming],[b])
        self.owner.player.state=QMediaPlayer.PausedState;self.owner.player.ms=2000
        self.assertEqual(capture(self.owner).current.position,2000);self.assertFalse(capture(self.owner).current.playing)
        self.owner.current=None
        self.assertEqual(capture(self.owner,state.rating).rating,RatingTarget(a,a))
        self.assertEqual(capture(self.owner).current.title,'Ничего не играет')
    def test_paid_loading_and_ordinary_pending_follow_real_selector(self):
        from test_donations import event
        ordinary=self.store.add('https://youtu.be/11111111111','pending')
        paid=event('overlay-test')
        donor=self.store.add(paid['url'],paid['viewer'],redemption=paid['event_key'],donation=paid)
        ready=self.ready(3,'Ready')
        rows=projected_upcoming(self.store)
        self.assertEqual([r.ident for r in rows],[donor,ready,ordinary])
        self.assertIn('Донат',rows[0].state);self.assertEqual(rows[1].state,'Готов')
    def test_album_child_and_remaining_tracks_exact_review(self):
        from albums import create_album
        from test_albums import album_metadata
        album,ids=create_album(self.store,self.root,album_metadata(),'AlbumRequester')
        parent=self.store.album_request(album)
        for i,ident in enumerate(ids):
            p=self.root/(ident+'.wav');p.write_bytes(b'fixture')
            self.store.update(ident,title='Child'+str(i),path=str(p),status='Готово',duration=44+i)
        self.store.update_album_progress(album);self.owner.current=parent['id'];self.owner.album_track_id=ids[0]
        self.store.update(parent['id'],status='Играет')
        s=capture(self.owner);self.assertEqual(s.current.title,'Child0');self.assertEqual(s.current.viewer,'AlbumRequester')
        self.assertEqual(s.rating,RatingTarget(parent['id'],ids[0]))
        self.assertEqual(s.upcoming[0].ident,ids[1])
        values={k:4 for k,_ in CRITERIA}
        self.assertEqual(self.manager.save_rating(s.rating,values,True),44)
        self.assertEqual(self.store.get(ids[0])['rating'],44);self.assertIsNone(self.store.get(parent['id'])['rating'])
        self.owner.album_track_id=ids[1]
        with self.assertRaisesRegex(ValueError,'изменился'):self.manager.save_rating(s.rating,values,True)
        self.assertIsNone(self.store.get(ids[1])['rating']);self.assertIsNone(target_row(self.store,RatingTarget(parent['id'],parent['id'])))
    def test_windows_animate_independently_and_minimize(self):
        self.enabled()
        self.owner.show()
        self.manager.toggle('all');QTest.qWait(350)
        self.assertTrue(all(w.isVisible() and w.desired for w in self.manager.windows.values()))
        self.owner.showMinimized();QTest.qWait(40)
        self.assertTrue(all(w.isVisible() for w in self.manager.windows.values()))
        self.manager.toggle('queue');QTest.qWait(250)
        self.assertFalse(self.manager.windows['queue'].isVisible())
        self.assertTrue(self.manager.windows['current'].isVisible())
        self.manager.toggle('all');QTest.qWait(250)
        self.assertFalse(any(w.isVisible() for w in self.manager.windows.values()))
        self.manager.toggle('current');self.manager.toggle('current');QTest.qWait(280)
        self.assertFalse(self.manager.windows['current'].isVisible())
    def test_palette_assets_and_render_at_multiple_scales(self):
        self.enabled()
        a=self.ready(4,'Очень длинное название '*30);self.owner.current=a
        self.manager.toggle('all');QTest.qWait(300)
        for key in PALETTES:
            for w in self.manager.windows.values():
                w.set_palette(key);self.assertFalse(w.pixmap(w.kind).isNull())
                for scale in (70,100,120):
                    w.set_scale(scale,QApplication.primaryScreen())
                    im=w.grab().toImage();self.assertFalse(im.isNull())
                    self.assertGreater(im.width(),100)
            current=self.manager.windows['current']
            self.assertFalse(current.pixmap('rotor').isNull());self.assertFalse(current.pixmap('hub').isNull())
    def test_dirty_rating_stale_rejected_and_keyboard_save_exact(self):
        self.enabled()
        a,b=self.ready(5,'A'),self.ready(6,'B')
        self.owner.current=a;self.manager.update_state();self.manager.toggle('rating');QTest.qWait(300)
        w=self.manager.windows['rating']
        if not w.text_enabled:w.toggle_text()
        for i,(k,_) in enumerate(CRITERIA):w.set_score(k,4,i)
        self.owner.current=b;self.manager.update_state()
        self.assertTrue(w.stale);self.assertEqual(w.target,RatingTarget(a,a));self.assertEqual(w.save_button.text(),'Новый трек')
        w.save();self.assertFalse(w.stale);self.assertEqual(w.target,RatingTarget(b,b))
        self.assertIsNone(self.store.get(a)['rating']);self.assertIsNone(self.store.get(b)['rating'])
        if not w.text_enabled:w.toggle_text()
        for i,(k,_) in enumerate(CRITERIA):w.set_score(k,5,i)
        w.save();self.assertEqual(self.store.get(b)['rating'],55)
        self.assertIsNone(self.store.get(a)['rating'])
    def test_position_roundtrip_negative_monitor_and_small_screen(self):
        r=QRect(-1920,21,1920,1000);size=QSize(700,232)
        pos=placement('current',{'x':-100,'y':9999},size,r)
        self.assertEqual(pos,QPoint(-1920,r.bottom()-size.height()+1))
        self.assertEqual(clamp_position(QPoint(-400,-300),size,r),QPoint(-700,21))
        c=defaults();c['widgets']['current'].update(enabled=True,screen='DEMO-DISPLAY',x=42,y=81,hotkey='Ctrl+Alt+1')
        write(self.root,c);self.assertEqual(load(self.root),c)
        c['widgets']['rating']['hotkey']='Ctrl+Alt+1';c['widgets']['rating']['enabled']=True
        with self.assertRaises(ValueError):self.manager.apply(c)
        self.assertEqual(load(self.root)['widgets']['current']['screen'],'DEMO-DISPLAY')
    def test_settings_real_enable_disable_and_recovery(self):
        ui=OverlaySettings(self.manager)
        try:
            ui.enabled['current'].setChecked(True);ui.keys['current'].clear();ui.master.clear()
            ui.palette.setCurrentIndex(ui.palette.findData('cobalt'));ui.apply()
            self.assertTrue(load(self.root)['widgets']['current']['enabled']);self.assertEqual(load(self.root)['palette'],'cobalt')
            self.manager.toggle('current');QTest.qWait(300)
            self.assertTrue(self.manager.windows['current'].isVisible())
            ui.enabled['current'].setChecked(False);ui.apply();QTest.qWait(250)
            self.assertFalse(self.manager.windows['current'].isVisible())
        finally:ui.close();ui.deleteLater()

if __name__=='__main__':unittest.main()
