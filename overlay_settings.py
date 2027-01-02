"""Persistent overlay controls and controller; no changes to the queue/bot protocol."""
import copy
import json
import time
from pathlib import Path
from PySide6.QtCore import QObject, QPoint,QRect,Qt,QTimer,QEvent
from PySide6.QtGui import QKeySequence
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtWidgets import (QApplication,QCheckBox,QComboBox,QFormLayout,QGridLayout,QGroupBox,
    QHBoxLayout,QKeySequenceEdit,QLabel,QPushButton,QSpinBox,QVBoxLayout)
from overlay_hotkeys import HotkeyBinder,HotkeyError
from overlay_model import capture,target_row
from overlay_widgets import CurrentWidget, QueueWidget,RatingWidget,PALETTES

KINDS=('current','queue','rating')
NAMES={'current':'Сейчас играет','queue':'Следующие треки','rating':'Оценка трека'}
DEFAULT_KEYS={'current':'Ctrl+Alt+1','queue':'Ctrl+Alt+2','rating':'Ctrl+Alt+3','all':'Ctrl+Alt+F8'}


def defaults():
    return {'palette':'green','scale':100,'master':DEFAULT_KEYS['all'],
            'widgets':{k:{'enabled':False,'hotkey':DEFAULT_KEYS[k],'screen':'','x':None,'y':None} for k in KINDS}}


def load(profile):
    result=defaults()
    try:obj=json.loads((profile/'overlay_widgets.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):return result
    if not isinstance(obj,dict):return result
    result['palette']=obj.get('palette') if obj.get('palette') in PALETTES else result['palette']
    scale=obj.get('scale')
    if type(scale) is int and 60<=scale<=120:result['scale']=scale
    if isinstance(obj.get('master'),str) and len(obj['master'])<80:result['master']=obj['master']
    widgets=obj.get('widgets')
    if not isinstance(widgets,dict):return result
    for k,item in widgets.items():
        if k not in KINDS or not isinstance(item,dict):continue
        row=result['widgets'][k]
        if type(item.get('enabled')) is bool:row['enabled']=item['enabled']
        for field in ('hotkey','screen'):
            if isinstance(item.get(field),str) and len(item[field])<200:row[field]=item[field]
        for field in ('x','y'):
            if type(item.get(field)) is int and abs(item[field])<100000:row[field]=item[field]
    return result


def write(profile,config):
    profile.mkdir(parents=True,exist_ok=True)
    file=profile/'overlay_widgets.json';temp=file.with_suffix('.tmp')
    temp.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
    temp.replace(file)


def clamp_position(pos,size,rect):
    """Qt coordinates can be negative for monitors to the left of the primary."""
    return QPoint(max(rect.x(),min(pos.x(),rect.right()-size.width()+1)),
                  max(rect.y(),min(pos.y(),rect.bottom()-size.height()+1)))


def placement(kind,row,size,rect):
    if row.get('x') is not None and row.get('y') is not None:
        pos=rect.topLeft()+QPoint(row['x'],row['y'])
    elif kind=='current':
        pos=QPoint(rect.x()+22,rect.bottom()-size.height()-22)
    elif kind=='queue':
        pos=QPoint(rect.right()-size.width()-22,rect.y()+22)
    else:
        pos=QPoint(rect.right()-size.width()-22,rect.y()+min(270,max(22,rect.height()-size.height()-22)))
    return clamp_position(pos,size,rect)


class OverlayManager(QObject):
    def __init__(self,owner,profile):
        super().__init__(owner)
        self.owner,self.profile=owner,profile
        self.config=load(profile)
        self.windows={}
        self.last_target=None;self.state=None
        self.closing=False;self.error=''
        self.last_capture=0.;self.changed=True
        self.settings=None
        self.layout_draft=None;self.layout_visibility={}
        self.binder=HotkeyBinder(owner,self.toggle)
        self.timer=QTimer(self);self.timer.setInterval(40);self.timer.timeout.connect(self.tick)
        if not getattr(owner,'smoke_test',False):
            try:self.binder.apply(self.bindings(self.config))
            except HotkeyError as exc:self.error=str(exc)
            self.timer.start()
        app=QApplication.instance()
        app.screenAdded.connect(self.screens_changed);app.screenRemoved.connect(self.screens_changed)
        app.installEventFilter(self)

    @staticmethod
    def bindings(config):
        active={k:config['widgets'][k]['hotkey'] for k in KINDS if config['widgets'][k]['enabled']}
        if active:active['all']=config['master']
        return active

    def apply(self,config):
        if self.editing:raise HotkeyError('Сначала сохрани или отмени расположение.')
        # The Windows implementation reserves new chords before releasing old,
        # and commits the settings only after successful registration.
        self.binder.apply(self.bindings(config),lambda _:write(self.profile,config))
        self.config=config;self.error=''
        for kind,window in self.windows.items():
            window.set_palette(config['palette'])
            self.place(kind,window)
            if not config['widgets'][kind]['enabled']:window.animate(False)
        self.refresh()

    @property
    def editing(self):return self.layout_draft is not None

    def active_config(self):return self.layout_draft if self.editing else self.config

    def screen_for(self,kind):
        saved=self.active_config()['widgets'][kind]['screen']
        screens=QApplication.screens()
        return next((s for s in screens if s.name()==saved),QApplication.primaryScreen())

    def place(self,kind,window):
        screen=self.screen_for(kind)
        if screen is None:return
        window.set_scale(self.active_config()['scale'],screen)
        row=self.active_config()['widgets'][kind]
        target=placement(kind,row,window.size(),screen.availableGeometry())
        window.anchor_pos=target
        if window.isVisible() and window.drag_origin is None:window.move(target)

    def get_window(self,kind):
        w=self.windows.get(kind)
        if w is None:
            w={'current':CurrentWidget,'queue':QueueWidget,'rating':RatingWidget}[kind](self)
            self.windows[kind]=w
            w.set_palette(self.config['palette']);self.place(kind,w)
        return w

    def toggle(self,kind):
        if self.closing or self.editing:return
        if kind=='all':
            enabled=[k for k in KINDS if self.config['widgets'][k]['enabled']]
            if not enabled:return
            show=not any(self.windows.get(k) and self.windows[k].desired for k in enabled)
            for k in enabled:self.set_visible(k,show)
        elif kind in KINDS and self.config['widgets'][kind]['enabled']:
            w=self.get_window(kind)
            self.set_visible(kind,not w.desired)

    def set_visible(self,kind,visible):
        if self.editing:return
        if visible and not self.config['widgets'][kind]['enabled']:return
        if not visible and kind not in self.windows:return
        w=self.get_window(kind)
        if visible:self.place(kind,w);self.refresh()
        w.animate(visible)

    def refresh(self):
        if self.closing:return
        self.changed=True
        if self.editing or any(self.config['widgets'][k]['enabled'] for k in KINDS):
            self.update_state()

    def update_state(self):
        self.state=capture(self.owner,self.last_target)
        self.last_target=self.state.rating
        self.last_capture=time.monotonic();self.changed=False
        if 'current' in self.windows:self.windows['current'].set_track(self.state.current)
        if 'queue' in self.windows:self.windows['queue'].set_rows(self.state.upcoming)
        if 'rating' in self.windows:self.windows['rating'].set_target(self.state.rating)

    def tick(self):
        if self.closing or not self.windows:return
        visible=any(w.isVisible() or w.desired for w in self.windows.values())
        if self.changed or visible and time.monotonic()-self.last_capture>=.25:
            self.update_state()
        if 'current' in self.windows:
            w=self.windows['current']
            if w.isVisible() and self.state:
                # Read live milliseconds cheaply between database snapshots.
                from dataclasses import replace
                track=self.state.current
                if track.ident:
                    duration=self.owner.player.duration() or track.duration
                    position=self.owner.player.position()
                    playing=self.owner.player.playbackState()==QMediaPlayer.PlayingState
                    w.set_track(replace(track,duration=max(0,duration),position=max(0,min(position,duration)) if duration else max(0,position),playing=playing))
                w.advance()

    def eventFilter(self,watched,event):
        if self.editing:
            if watched is self.owner and (event.type()==QEvent.Hide or
                    event.type()==QEvent.WindowStateChange and self.owner.isMinimized()):
                self.cancel_layout('Расположение не сохранено: окно свёрнуто.')
            elif event.type()==QEvent.KeyPress and event.key()==Qt.Key_Escape:
                self.cancel_layout();return True
        return super().eventFilter(watched,event)

    def begin_layout(self):
        if self.closing or self.editing:return
        self.layout_draft=copy.deepcopy(self.config)
        self.layout_visibility={k:bool(self.windows.get(k) and self.windows[k].desired) for k in KINDS}
        for k in KINDS:
            w=self.get_window(k);w.stop_animation();self.place(k,w)
            w.move(w.anchor_pos);w.set_layout_editing(True);w.show();w.raise_()
        self.refresh()
        if self.settings:self.settings.layout_mode_changed()

    def _layout_position(self,kind,window):
        screen=QApplication.screenAt(window.frameGeometry().center()) or self.screen_for(kind)
        if screen is None:return
        window.set_scale(self.layout_draft['scale'],screen)
        target=clamp_position(window.pos(),window.size(),screen.availableGeometry())
        offset=target-screen.availableGeometry().topLeft()
        self.layout_draft['widgets'][kind].update(screen=screen.name(),x=offset.x(),y=offset.y())
        window.move(target);window.anchor_pos=target

    def layout_select_screen(self,kind,screen_name):
        if not self.editing:return
        row=self.layout_draft['widgets'][kind]
        if row['screen']==screen_name:return
        row.update(screen=screen_name,x=None,y=None)
        self.place(kind,self.get_window(kind))

    def default_layout(self):
        if not self.editing:self.begin_layout()
        if not self.editing:return
        for k in KINDS:
            self.layout_draft['widgets'][k].update(x=None,y=None)
            self.place(k,self.get_window(k))
        if self.settings:self.settings.notice.setText('Положение по умолчанию. Нажми «Сохранить расположение».')

    def save_layout(self):
        if not self.editing:return False
        candidate=copy.deepcopy(self.config)
        for k in KINDS:
            row=self.layout_draft['widgets'][k]
            screen=self.screen_for(k)
            if screen and row['screen'] and screen.name()!=row['screen']:
                # Disconnected display: persist the actual fallback monitor and position.
                self._layout_position(k,self.windows[k]);row=self.layout_draft['widgets'][k]
            candidate['widgets'][k].update({name:row[name] for name in ('screen','x','y')})
        try:write(self.profile,candidate)
        except OSError:
            self.error='Не удалось сохранить расположение. Попробуй ещё раз или отмени.'
            if self.settings:self.settings.notice.setText(self.error)
            return False
        self.config=candidate;self.error=''
        self._end_layout('Расположение сохранено.');return True

    def cancel_layout(self,message='Расположение не изменено.'):
        if self.editing:self._end_layout(message)

    def _end_layout(self,message):
        previous=self.layout_visibility
        self.layout_draft=None;self.layout_visibility={}
        for k,w in self.windows.items():
            w.stop_animation();w.set_layout_editing(False);self.place(k,w)
            w.move(w.anchor_pos);w.desired=previous.get(k,False)
            if w.desired:w.show()
            else:w.hide()
        if self.settings:
            self.settings.layout_mode_changed();self.settings.notice.setText(message+' '+self.binder.label)

    def moved(self,kind,window):
        if self.editing:
            self._layout_position(kind,window)
            if self.settings:self.settings.update_screens()
            return
        screen=QApplication.screenAt(window.frameGeometry().center()) or self.screen_for(kind)
        if screen is None:return
        window.set_scale(self.config['scale'],screen)
        target=clamp_position(window.pos(),window.size(),screen.availableGeometry())
        row=self.config['widgets'][kind]
        offset=target-screen.availableGeometry().topLeft()
        updated=json.loads(json.dumps(self.config))
        updated['widgets'][kind].update(screen=screen.name(),x=offset.x(),y=offset.y())
        try:write(self.profile,updated)
        except OSError:
            self.error='Не удалось сохранить позицию виджета.'
            if self.settings:self.settings.notice.setText(self.error)
        else:
            self.config=updated
            if self.settings:self.settings.update_screens()
        window.move(target);window.anchor_pos=target

    def screens_changed(self,*_):
        if self.closing:return
        for kind,window in self.windows.items():self.place(kind,window)
        if self.settings:self.settings.update_screens()

    def save_rating(self,target,values,text_enabled):
        if self.closing:raise ValueError('Приложение закрывается.')
        if self.editing:raise ValueError('Сначала закончи настройку расположения.')
        latest=capture(self.owner,self.last_target).rating
        if not target or target!=latest:
            raise ValueError('Трек изменился · выбери новый')
        row=target_row(self.owner.store,target)
        if not row:raise ValueError('Трек больше не существует')
        from ratings import details,review_mode
        if review_mode(details(row))!='track':
            raise ValueError('Другой режим · основное окно')
        # Same persistence and completion path as Main.save_rating, exact row ID
        # rather than Main's selected review (which can refer to an unrelated song).
        total=self.owner.persist_rating(row,dict(values),bool(text_enabled),row.get('comment',''),'track')
        if self.owner.selected() and self.owner.selected()['id']==row['id']:
            # Main.refresh already retained the unsaved comment for this ID.
            draft_comment=self.owner.comment.text()
            self.owner.load_rating()
            self.owner.comment.setText(draft_comment)
        return total

    def shutdown(self):
        if self.closing:return
        if self.editing:self.cancel_layout()
        self.closing=True;self.timer.stop();self.binder.shutdown()
        app=QApplication.instance()
        app.removeEventFilter(self)
        try:app.screenAdded.disconnect(self.screens_changed);app.screenRemoved.disconnect(self.screens_changed)
        except (RuntimeError,TypeError):pass
        for w in self.windows.values():
            if w.animation:w.animation.stop()
            w.hide();w.close();w.deleteLater()
        self.windows.clear()


class OverlaySettings(QGroupBox):
    def __init__(self,manager):
        super().__init__('ВИДЖЕТЫ · OVERLAY')
        self.manager=manager;manager.settings=self
        layout=QVBoxLayout(self)
        hint=QLabel('Независимые окна поверх приложений. Основное TwitchTune можно свернуть или перенести на другой монитор. '
                    'Показывай их кнопкой или горячей клавишей. Для расположения открой режим настройки. '
                    'Оценка привязана к конкретному треку, а не к выделенной строке в очереди.')
        hint.setWordWrap(True);layout.addWidget(hint)
        form=QFormLayout();layout.addLayout(form)
        self.palette=QComboBox()
        for key,palette in PALETTES.items():self.palette.addItem(palette[0],key)
        self.palette.setCurrentIndex(self.palette.findData(manager.config['palette']))
        form.addRow('Палитра',self.palette)
        self.scale=QSpinBox();self.scale.setRange(60,120);self.scale.setSuffix('%');self.scale.setSingleStep(5);self.scale.setValue(manager.config['scale'])
        form.addRow('Размер',self.scale)
        self.enabled={};self.keys={};self.screens={};self.buttons={}
        grid=QGridLayout();layout.addLayout(grid)
        for col,label in enumerate(('Виджет','Вкл.','Клавиша','Монитор','Показать')):
            grid.addWidget(QLabel(label),0,col)
        for i,k in enumerate(KINDS,1):
            row=manager.config['widgets'][k]
            grid.addWidget(QLabel(NAMES[k]),i,0)
            enabled=QCheckBox();enabled.setChecked(row['enabled']);enabled.setAccessibleName('Включить '+NAMES[k]);self.enabled[k]=enabled;grid.addWidget(enabled,i,1)
            key=QKeySequenceEdit(QKeySequence(row['hotkey']));key.setMaximumSequenceLength(1);key.setClearButtonEnabled(True)
            key.setAccessibleName('Клавиша '+NAMES[k]);self.keys[k]=key;grid.addWidget(key,i,2)
            screen=QComboBox();self.screens[k]=screen;grid.addWidget(screen,i,3)
            screen.currentIndexChanged.connect(lambda _,k=k:manager.layout_select_screen(k,self.screens[k].currentData() or ''))
            button=QPushButton('Показать / скрыть');button.clicked.connect(lambda _,k=k:manager.toggle(k));self.buttons[k]=button;grid.addWidget(button,i,4)
        self.master=QKeySequenceEdit(QKeySequence(manager.config['master']));self.master.setMaximumSequenceLength(1);self.master.setClearButtonEnabled(True)
        form.addRow('Все виджеты',self.master)
        row=QHBoxLayout();layout.addLayout(row)
        self.apply_button=QPushButton('Применить');self.apply_button.setObjectName('primary');self.apply_button.clicked.connect(self.apply);row.addWidget(self.apply_button)
        self.all_button=QPushButton('Показать / скрыть все');self.all_button.clicked.connect(lambda:manager.toggle('all'));row.addWidget(self.all_button)
        row.addStretch(1)
        placement=QGroupBox('РАСПОЛОЖЕНИЕ ВИДЖЕТОВ');placement_row=QVBoxLayout(placement)
        self.layout_hint=QLabel('Покажи все три виджета, перетащи куда нужно и сохрани расположение.')
        self.layout_hint.setWordWrap(True);placement_row.addWidget(self.layout_hint)
        controls=QHBoxLayout();placement_row.addLayout(controls)
        self.layout_start=QPushButton('Настроить расположение');self.layout_start.setObjectName('primary')
        self.layout_start.clicked.connect(manager.begin_layout);controls.addWidget(self.layout_start)
        self.layout_save=QPushButton('Сохранить расположение');self.layout_save.setObjectName('primary')
        self.layout_save.clicked.connect(manager.save_layout);controls.addWidget(self.layout_save)
        self.layout_default=QPushButton('По умолчанию');self.layout_default.clicked.connect(manager.default_layout);controls.addWidget(self.layout_default)
        self.layout_cancel=QPushButton('Отмена');self.layout_cancel.clicked.connect(lambda:manager.cancel_layout());controls.addWidget(self.layout_cancel)
        controls.addStretch(1);layout.addWidget(placement)
        self.notice=QLabel(manager.error or manager.binder.label);self.notice.setWordWrap(True);self.notice.setTextFormat(Qt.PlainText);layout.addWidget(self.notice)
        self.layout_mode_changed()

    def layout_mode_changed(self):
        editing=self.manager.editing
        self.layout_start.setVisible(not editing);self.layout_save.setVisible(editing);self.layout_cancel.setVisible(editing)
        self.layout_hint.setText('Режим перемещения: перетаскивай любую часть виджета мышью. Выбери монитор или перетащи на другой. Сохранить — запомнить, Отмена / Esc — вернуть обратно.' if editing else 'Покажи все три виджета, перетащи куда нужно и сохрани расположение.')
        for control in [self.palette,self.scale,self.master,self.apply_button,self.all_button,*self.enabled.values(),*self.keys.values()]:control.setEnabled(not editing)
        self.update_screens()
        if editing:self.notice.setText('Режим расположения: изменения ещё не сохранены.')

    def update_screens(self):
        for k,combo in self.screens.items():
            choice=self.manager.active_config()['widgets'][k]['screen']
            combo.blockSignals(True);combo.clear();combo.addItem('Основной монитор','')
            for i,screen in enumerate(QApplication.screens(),1):
                g=screen.geometry();combo.addItem(f'{i} · {screen.name()} · {g.width()}×{g.height()}',screen.name())
            if choice and combo.findData(choice)<0:combo.addItem(choice+' (отключён)',choice)
            combo.setCurrentIndex(max(0,combo.findData(choice)));combo.blockSignals(False)
            self.buttons[k].setEnabled(not self.manager.editing and self.manager.config['widgets'][k]['enabled'])

    def apply(self,reset=False):
        if self.manager.editing:return
        config=json.loads(json.dumps(self.manager.config))
        config['palette']=self.palette.currentData();config['scale']=self.scale.value()
        config['master']=self.master.keySequence().toString(QKeySequence.PortableText)
        for k in KINDS:
            row=config['widgets'][k];screen=self.screens[k].currentData() or ''
            if reset or screen!=row['screen']:row['x']=row['y']=None
            row.update(enabled=self.enabled[k].isChecked(),hotkey=self.keys[k].keySequence().toString(QKeySequence.PortableText),screen=screen)
        try:self.manager.apply(config)
        except (HotkeyError,OSError) as exc:self.notice.setText(str(exc));return
        self.notice.setText('Сохранено. '+self.manager.binder.label)
        self.update_screens()

    def reset(self):
        self.manager.default_layout()
