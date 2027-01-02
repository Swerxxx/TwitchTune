"""Layout editor uses real Qt widgets and a transactional profile draft."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QEvent,QPoint,QPointF,QRect,Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from core import QueueStore
from overlay_settings import OverlayManager,OverlaySettings,defaults,load,placement,KINDS
from ratings import CRITERIA
from test_overlays import Owner


def drag(window,dest):
    """Send the actual move shield pointer events with absolute desktop coordinates."""
    layer=window.move_layer
    local=QPoint(layer.width()//2,layer.height()//2)
    start=window.pos()+local
    end=QPoint(dest)+local
    for event_type,point,button,buttons in ((QEvent.MouseButtonPress,start,Qt.LeftButton,Qt.LeftButton),
            (QEvent.MouseMove,end,Qt.NoButton,Qt.LeftButton),
            (QEvent.MouseButtonRelease,end,Qt.LeftButton,Qt.NoButton)):
        event=QMouseEvent(event_type,QPointF(local),QPointF(point),button,buttons,Qt.NoModifier)
        QApplication.sendEvent(layer,event)


class Screen:
    def __init__(self,name,rect):self._name=name;self.rect=rect
    def name(self):return self._name
    def geometry(self):return self.rect
    def availableGeometry(self):return self.rect


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.store=QueueStore(':memory:');self.owner=Owner(self.store);self.owner.show()
        self.m=OverlayManager(self.owner,self.root);self.ui=OverlaySettings(self.m)
        self.config=defaults();self.config['master']=''
        self.config['scale']=60;self.config['palette']='cobalt'
        for row in self.config['widgets'].values():row['hotkey']=''
        self.config['widgets']['current']['enabled']=True
        self.m.apply(self.config);self.ui.update_screens()

    def tearDown(self):
        self.m.shutdown();self.ui.close();self.ui.deleteLater();self.owner.close();self.owner.deleteLater()
        self.app.processEvents();self.store.db.close();self.temp.cleanup()

    def test_drag_all_save_restore_reopen_and_defaults(self):
        self.m.toggle('current');QTest.qWait(300)
        self.ui.layout_start.click()
        self.assertTrue(self.m.editing);self.assertTrue(all(w.isVisible() and w.move_layer.isVisible() for w in self.m.windows.values()))
        before=load(self.root);rect=QApplication.primaryScreen().availableGeometry()
        for i,k in enumerate(KINDS):
            w=self.m.windows[k];drag(w,rect.topLeft()+QPoint(15+12*i,20+15*i))
        self.assertEqual(load(self.root),before);self.m.toggle('all')
        self.assertTrue(all(w.isVisible() for w in self.m.windows.values()))
        self.ui.layout_save.click();self.assertFalse(self.m.editing)
        saved=load(self.root)
        for i,k in enumerate(KINDS):
            self.assertEqual((saved['widgets'][k]['x'],saved['widgets'][k]['y']),(15+12*i,20+15*i))
            self.assertEqual(saved['widgets'][k]['enabled'],before['widgets'][k]['enabled'])
        self.assertTrue(self.m.windows['current'].isVisible());self.assertFalse(self.m.windows['queue'].isVisible());self.assertFalse(self.m.windows['rating'].isVisible())
        # Reconstruct a real manager from disk, like restarting the application.
        self.m.shutdown();other=OverlayManager(self.owner,self.root)
        try:
            self.assertEqual(other.config,saved)
            other.begin_layout()
            for i,k in enumerate(KINDS):self.assertEqual(other.windows[k].pos(),rect.topLeft()+QPoint(15+12*i,20+15*i))
            other.default_layout();self.assertEqual(load(self.root),saved)
            for k,w in other.windows.items():self.assertEqual(w.pos(),placement(k,{'x':None,'y':None},w.size(),rect))
            self.assertTrue(other.save_layout())
            reset=load(self.root)
            self.assertTrue(all(row['x'] is None and row['y'] is None for row in reset['widgets'].values()))
            self.assertEqual(reset['palette'],'cobalt');self.assertEqual(reset['scale'],60)
        finally:other.shutdown()

    def test_cancel_escape_minimize_and_save_failure(self):
        self.ui.layout_start.click();initial=load(self.root)
        drag(self.m.windows['current'],QPoint(22,33))
        with patch('overlay_settings.write',side_effect=OSError('disk full')):
            self.assertFalse(self.m.save_layout());self.assertTrue(self.m.editing)
        self.assertEqual(load(self.root),initial)
        QTest.keyClick(self.owner,Qt.Key_Escape);self.assertFalse(self.m.editing);self.assertEqual(load(self.root),initial)
        self.ui.layout_default.click();self.assertTrue(self.m.editing)
        self.ui.layout_cancel.click();self.assertFalse(self.m.editing)
        self.ui.layout_start.click();drag(self.m.windows['queue'],QPoint(10,20))
        self.owner.showMinimized();QTest.qWait(30)
        self.assertFalse(self.m.editing);self.assertEqual(load(self.root),initial)
        self.assertFalse(any(w.isVisible() for w in self.m.windows.values()))

    def test_rating_shield_and_keyboard_do_not_edit_or_save(self):
        ident=self.store.add('https://youtu.be/12345678901','fixture')
        self.store.update(ident,title='Fixture',status='Играет');self.owner.current=ident
        self.m.begin_layout();rating=self.m.windows['rating'];self.assertFalse(rating.save_button.isEnabled())
        original=dict(rating.values)
        rating.set_score('beat',6,1);rating.key_score(6);rating.toggle_text();rating.save()
        self.assertEqual(rating.values,original);self.assertIsNone(self.store.get(ident)['rating'])
        drag(rating,QPoint(35,45));self.assertIsNone(self.store.get(ident)['rating'])
        self.m.cancel_layout();self.assertFalse(rating.move_layer.isVisible())
        self.assertTrue(rating.buttons['beat'][0].isEnabled())

    def test_monitor_selection_cross_display_and_disconnect(self):
        primary=Screen('Primary',QRect(0,0,1920,1080));left=Screen('Left',QRect(-1600,25,1600,900));screens=[primary,left]
        at=lambda p:next((s for s in screens if s.rect.contains(p)),None)
        with patch.object(QApplication,'screens',side_effect=lambda:screens),patch.object(QApplication,'primaryScreen',return_value=primary),patch.object(QApplication,'screenAt',side_effect=at):
            self.ui.layout_start.click();self.ui.screens['rating'].setCurrentIndex(self.ui.screens['rating'].findData('Left'))
            self.assertTrue(left.rect.contains(self.m.windows['rating'].pos()))
            drag(self.m.windows['current'],QPoint(-1500,100))
            self.assertEqual(self.m.layout_draft['widgets']['current']['screen'],'Left')
            self.assertEqual(self.m.layout_draft['widgets']['current']['x'],100)
            self.assertEqual(self.m.layout_draft['widgets']['current']['y'],75)
            screens.remove(left);self.m.screens_changed()
            self.assertTrue(primary.rect.contains(self.m.windows['current'].pos()))
            self.assertTrue(self.m.save_layout());saved=load(self.root)
            self.assertEqual(saved['widgets']['current']['screen'],'Primary')
            self.assertEqual(saved['widgets']['rating']['screen'],'Primary')

if __name__=='__main__':unittest.main()
