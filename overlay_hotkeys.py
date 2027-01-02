"""Platform adapter for the reviewed Windows hotkey implementation."""
import os
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence,QShortcut
from PySide6.QtWidgets import QApplication
from widget_hotkeys import WidgetHotkeys,parse,ACTIONS


class HotkeyError(ValueError):
    pass


def chord(value):
    return None if not value else parse(value)


class HotkeyBinder:
    def __init__(self,parent,fire,*,windows=None,user32=None):
        self.parent,self.fire=parent,fire
        self.windows=os.name=='nt' if windows is None else windows
        self.native=WidgetHotkeys(QApplication.instance(),fire,api=user32) if self.windows else None
        self.shortcuts={};self.values={};self.closed=False

    @property
    def label(self):
        return 'Глобальные клавиши Windows' if self.windows else 'Клавиши работают только при активном TwitchTune (нет Windows RegisterHotKey)'

    def apply(self,values,persist=None):
        if self.closed:raise HotkeyError('Привязки уже закрыты.')
        if set(values)-set(ACTIONS):raise HotkeyError('Неизвестное действие.')
        seen=set()
        try:
            for v in values.values():
                c=chord(v)
                if c is not None:
                    if c in seen:raise HotkeyError('Одна клавиша назначена двум действиям.')
                    seen.add(c)
            if self.native:
                self.native.replace(values,persist)
            else:
                if persist:persist(dict(values))
                for q in self.shortcuts.values():q.setEnabled(False);q.deleteLater()
                self.shortcuts={}
                for name,value in values.items():
                    if not value:continue
                    q=QShortcut(QKeySequence(value),self.parent);q.setContext(Qt.ApplicationShortcut);q.setAutoRepeat(False)
                    q.activated.connect(lambda key=name:self.fire(key));self.shortcuts[name]=q
            self.values=dict(values)
        except (ValueError,OSError) as exc:
            raise HotkeyError(str(exc)) from None

    def shutdown(self):
        if self.closed:return
        if self.native:self.native.close()
        for q in self.shortcuts.values():q.setEnabled(False);q.deleteLater()
        self.shortcuts.clear();self.closed=True
