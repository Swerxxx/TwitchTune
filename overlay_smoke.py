"""Packaged Windows preview check. Only enabled with explicit isolated smoke profile."""
from pathlib import Path
import copy
import os
from PySide6.QtCore import QTimer
from overlay_settings import defaults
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
            if health_file:
                from binary_updates import write_health_marker
                from release_version import VERSION
                write_health_marker(health_file,profile,VERSION)
            (profile/'widgets-smoke.ok').write_text('three real widgets, three palettes, active rating, minimized owner, show/hide',encoding='utf-8')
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
            import ctypes
            from widget_hotkeys import WM_HOTKEY
            ident=next(i for i,k in manager.binder.native.actions.items() if k=='all')
            thread=ctypes.windll.kernel32.GetCurrentThreadId()
            assert ctypes.windll.user32.PostThreadMessageW(thread,WM_HOTKEY,ident,(0x86<<16)|7)
        else:manager.toggle('all')
        QTimer.singleShot(500,verify)
    except Exception as exc:fail(exc)
