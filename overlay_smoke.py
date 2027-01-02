"""Packaged Windows preview check. Only enabled with explicit isolated smoke profile."""
from pathlib import Path
import copy
import os
from PySide6.QtCore import QTimer,QEvent,QPoint,QPointF,Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from overlay_settings import defaults,load,KINDS,clamp_position
from overlay_widgets import PALETTES
from ratings import CRITERIA


def run_widgets_smoke(window,app,health_file):
    profile=window.overlay_manager.profile
    manager=window.overlay_manager
    def fail(error):
        (profile/'widgets-smoke-error.txt').write_text(str(error),encoding='utf-8')
        manager.shutdown();window.close();app.exit(1)
    def verify():
        try:
            assert all(manager.windows[k].isVisible() for k in ('current','queue','rating'))
            window.showMinimized()
            assert all(manager.windows[k].isVisible() for k in ('current','queue','rating'))
            for palette in PALETTES:
                for widget in manager.windows.values():
                    widget.set_palette(palette)
                    assert not widget.pixmap(widget.kind).isNull()
                    assert not widget.grab().isNull()
            assert not manager.windows['current'].pixmap('rotor').isNull()
            assert manager.state.current.title=='Widget smoke track'
            assert manager.save_rating(manager.state.rating,{k:4 for k,_ in CRITERIA},True)==44
            assert window.store.get(window.current)['rating']==44
            manager.toggle('all')
            QTimer.singleShot(320,finish)
        except Exception as exc:fail(exc)
    def finish():
        try:
            assert not any(w.isVisible() for w in manager.windows.values())
            window.showNormal();window.tabs.setCurrentIndex(3);window.select_settings('widgets')
            config=copy.deepcopy(manager.config);config['scale']=60;config['widgets']['rating']['enabled']=False
            manager.apply(config)
            before=load(profile);ui=window.overlay_settings;ui.layout_start.click()
            assert manager.editing and all(w.isVisible() and w.move_layer.isVisible() for w in manager.windows.values())
            rect=QApplication.primaryScreen().availableGeometry()
            positions={}
            for i,k in enumerate(KINDS):
                w=manager.windows[k];layer=w.move_layer;local=QPoint(layer.width()//2,layer.height()//2)
                dest=clamp_position(rect.topLeft()+QPoint(5+3*i,8+5*i),w.size(),rect)
                start=w.pos()+local;end=dest+local
                for event_type,point,button,buttons in ((QEvent.MouseButtonPress,start,Qt.LeftButton,Qt.LeftButton),
                        (QEvent.MouseMove,end,Qt.NoButton,Qt.LeftButton),
                        (QEvent.MouseButtonRelease,end,Qt.LeftButton,Qt.NoButton)):
                    QApplication.sendEvent(layer,QMouseEvent(event_type,QPointF(local),QPointF(point),button,buttons,Qt.NoModifier))
                positions[k]=w.pos()
            assert load(profile)==before and not manager.windows['rating'].save_button.isEnabled()
            ui.layout_save.click();assert not manager.editing and not any(w.isVisible() for w in manager.windows.values())
            saved=load(profile)
            assert not saved['widgets']['rating']['enabled']
            ui.layout_start.click()
            assert all(manager.windows[k].pos()==positions[k] for k in KINDS)
            ui.layout_default.click();assert load(profile)==saved
            ui.layout_cancel.click();assert load(profile)==saved
            ui.layout_default.click();ui.layout_save.click()
            assert not manager.editing and all(r['x'] is None and r['y'] is None for r in load(profile)['widgets'].values())
            if health_file:
                from binary_updates import write_health_marker
                from release_version import VERSION
                write_health_marker(health_file,profile,VERSION)
            (profile/'widgets-smoke.ok').write_text('three real widgets, three palettes, active rating, minimized owner, show/hide; layout drag/save/reopen/default/cancel with disabled widget',encoding='utf-8')
            manager.shutdown();window.close();app.quit()
        except Exception as exc:fail(exc)
    try:
        # Never publish/load media. The profile is a dedicated test directory.
        track=window.store.add('https://youtu.be/12345678901','Synthetic viewer')
        window.store.update(track,title='Widget smoke track',status='Играет',duration=120)
        nxt=window.store.add('https://youtu.be/12345678902','Second viewer')
        window.store.update(nxt,title='Widget smoke next',status='Ожидает загрузки')
        window.current=track
        config=defaults()
        for row in config['widgets'].values():row.update(enabled=True,hotkey='')
        config['master']='Ctrl+Alt+Shift+F23' if os.name=='nt' else ''
        manager.apply(config);manager.update_state()
        if os.name=='nt':
            from widget_hotkeys import WM_HOTKEY
            native=manager.binder.native
            ident=next(i for i,k in native.actions.items() if k=='all')
            assert native.hwnd and native.api.PostMessageW(native.hwnd,WM_HOTKEY,ident,(0x86<<16)|7)
        else:manager.toggle('all')
        QTimer.singleShot(500,verify)
    except Exception as exc:fail(exc)
