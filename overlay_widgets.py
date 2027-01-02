"""Independent, frameless Qt widgets; no networking or screen capture."""
from pathlib import Path
import math
import time

from PySide6.QtCore import Qt, QPoint, QPointF, QRect, QRectF, QSize, QTimer, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QPixmap, QLinearGradient, QShortcut
from PySide6.QtWidgets import QApplication, QWidget, QPushButton
from ratings import CRITERIA
from overlay_model import Track, target_row, rating_fields, rating_total

ASSETS=Path(__file__).resolve().parent/'assets'/'overlays'
PALETTES={
    'green':('Грязно-зелёный','#bdff25','#c4ceae','#222c16'),
    'cobalt':('Кобальт','#5f9eff','#bacded','#1c2a43'),
    'ice':('Ледяной био','#81ecf1','#abd3db','#1b3338'),
}
SIZES={'current':(720,236),'queue':(780,236),'rating':(350,510)}

def timecode(ms):
    s=max(0,int(ms)//1000)
    return f'{s//3600}:{s%3600//60:02}:{s%60:02}' if s>=3600 else f'{s//60}:{s%60:02}'

def short_text(value):
    return ' '.join(str(value or '').split())


class LayoutMoveLayer(QWidget):
    """Full-window input shield in layout mode; no rating controls receive input."""
    def __init__(self,window):
        super().__init__(window)
        self.window=window;self.origin=None;self.start=None
        self.setMouseTracking(True);self.setCursor(Qt.OpenHandCursor)
        self.setAccessibleName('Перетащить '+window.windowTitle())
        self.hide()

    def paintEvent(self,event):
        p=QPainter(self);p.setRenderHint(QPainter.Antialiasing)
        # Nonzero alpha ensures even the transparent corners are draggable on Windows.
        p.fillRect(self.rect(),QColor(16,25,12,16))
        color=self.window.accent
        p.setPen(QPen(color,2,Qt.DashLine));p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(self.rect().adjusted(2,2,-3,-3),6,6)
        f=QFont('Segoe UI');f.setPixelSize(13);f.setBold(True);p.setFont(f)
        text='ПЕРЕТАЩИ МЫШЬЮ';width=min(self.width()-12,QFontMetrics(f).horizontalAdvance(text)+42)
        bar=QRect((self.width()-width)//2,6,width,26)
        p.setPen(QPen(color,1));p.setBrush(QColor('#111710'));p.drawRoundedRect(bar,5,5)
        p.setPen(color);p.drawText(bar,Qt.AlignCenter,text)
        p.end()

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.origin=event.globalPosition().toPoint();self.start=self.window.pos()
            self.window.raise_();self.setCursor(Qt.ClosedHandCursor);event.accept()
        else:event.accept()

    def mouseMoveEvent(self,event):
        if self.origin is not None:
            self.window.move(self.start+event.globalPosition().toPoint()-self.origin)
        event.accept()

    def mouseReleaseEvent(self,event):
        if self.origin is not None and event.button()==Qt.LeftButton:
            self.window.move(self.start+event.globalPosition().toPoint()-self.origin)
            self.origin=self.start=None;self.setCursor(Qt.OpenHandCursor)
            self.window.manager.moved(self.window.kind,self.window)
        event.accept()

    def reset_drag(self):
        self.origin=self.start=None;self.setCursor(Qt.OpenHandCursor)



class OverlayWindow(QWidget):
    def __init__(self,kind,manager,interactive=False):
        flags=Qt.Tool|Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint
        if not interactive:
            flags|=Qt.WindowDoesNotAcceptFocus
        super().__init__(None,flags)
        self.kind,self.manager=kind,manager
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_QuitOnClose,False)
        if not interactive:self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle('TwitchTune · '+{'current':'Сейчас играет','queue':'Далее','rating':'Оценка'}[kind])
        self.base_w,self.base_h=SIZES[kind]
        self.palette_key='green'
        self.pixmaps={}
        self.drag_origin=None
        self.drag_start=None
        self.anchor_pos=QPoint()
        self.desired=False
        self.animation=None
        self.layout_editing=False;self.move_layer=None
        self.resize(self.base_w,self.base_h)
        self.setMouseTracking(True)

    def pixmap(self,name):
        key=(self.palette_key,name)
        if key not in self.pixmaps:
            file={'current':'now_shell','rotor':'disc'}.get(name,name)
            self.pixmaps[key]=QPixmap(str(ASSETS/self.palette_key/(file+'.png')))
        return self.pixmaps[key]

    def set_palette(self,key):
        self.palette_key=key if key in PALETTES else 'green'
        self.update_style()
        self.update()

    def update_style(self):pass

    @property
    def accent(self):return QColor(PALETTES[self.palette_key][1])
    @property
    def muted(self):return QColor(PALETTES[self.palette_key][2])
    @property
    def panel(self):return QColor(PALETTES[self.palette_key][3])

    def set_scale(self,scale,screen):
        available=screen.availableGeometry()
        factor=min(scale/100,available.width()/self.base_w,available.height()/self.base_h)
        self.setFixedSize(max(1,round(self.base_w*factor)),max(1,round(self.base_h*factor)))
        self.layout_controls()

    def layout_controls(self):pass

    def scaled(self,x,y,w,h):
        return QRect(round(x*self.width()/self.base_w),round(y*self.height()/self.base_h),
                     max(1,round(w*self.width()/self.base_w)),max(1,round(h*self.height()/self.base_h)))

    def paint_shell(self,p):
        image=self.pixmap(self.kind)
        if not image.isNull():
            p.drawPixmap(QRectF(0,0,self.base_w,self.base_h),image,QRectF(image.rect()))
        else:
            rect=QRectF(5,5,self.base_w-10,self.base_h-10)
            g=QLinearGradient(0,0,self.base_w,self.base_h)
            g.setColorAt(0,QColor('#090d0d'));g.setColorAt(.28,self.panel);g.setColorAt(.5,QColor('#101515'));g.setColorAt(1,QColor('#080909'))
            p.setPen(QPen(self.muted,2));p.setBrush(g);p.drawRoundedRect(rect,22,22)
            p.setBrush(Qt.NoBrush);p.setPen(QPen(self.accent,1));p.drawRoundedRect(rect.adjusted(6,6,-6,-6),18,18)

    def text(self,p,value,rect,size,color=None,bold=False,align=Qt.AlignLeft|Qt.AlignVCenter):
        f=QFont('Segoe UI');f.setPixelSize(size);f.setBold(bold)
        p.setFont(f);p.setPen(color or self.accent)
        r=QRectF(*rect)
        line=QFontMetrics(f).elidedText(short_text(value),Qt.ElideRight,max(1,int(r.width())))
        p.drawText(r,align,line)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing);p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.scale(self.width()/self.base_w,self.height()/self.base_h)
        self.paint_shell(p)
        self.paint_content(p)
        p.end()

    def paint_content(self,p):pass

    def animate(self,visible,position=None):
        self.desired=bool(visible)
        if position is not None:self.anchor_pos=QPoint(position)
        if self.animation:
            self.animation.stop();self.animation.deleteLater();self.animation=None
        if visible:
            if not self.isVisible():
                self.move(self.anchor_pos+QPoint(-26,12))
                self.setWindowOpacity(0.)
                self.show()
            destination=self.anchor_pos;opacity=1.
        else:
            if not self.isVisible():return
            destination=self.anchor_pos+QPoint(-26,12);opacity=0.
        group=QParallelAnimationGroup(self)
        for prop,start,end in ((b'pos',self.pos(),destination),(b'windowOpacity',self.windowOpacity(),opacity)):
            animation=QPropertyAnimation(self,prop,group);animation.setDuration(270 if visible else 200)
            animation.setStartValue(start);animation.setEndValue(end)
            animation.setEasingCurve(QEasingCurve.OutCubic if visible else QEasingCurve.InCubic)
            group.addAnimation(animation)
        def done():
            if self.animation is group:
                if not self.desired:self.hide()
                else:self.move(self.anchor_pos);self.setWindowOpacity(1.)
                self.animation=None
            group.deleteLater()
        group.finished.connect(done)
        self.animation=group;group.start()

    def set_layout_editing(self,active):
        self.layout_editing=bool(active)
        if active and self.move_layer is None:self.move_layer=LayoutMoveLayer(self)
        self.drag_origin=self.drag_start=None;self.unsetCursor()
        if self.move_layer:
            self.move_layer.reset_drag();self.move_layer.setGeometry(self.rect())
            self.move_layer.setVisible(active)
            if active:self.move_layer.raise_()
        # In a rating widget this also disables buttons and keyboard edits.
        self.layout_editing_changed()

    def layout_editing_changed(self):pass

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if self.move_layer:self.move_layer.setGeometry(self.rect())

    def stop_animation(self):
        if self.animation:
            self.animation.stop();self.animation.deleteLater();self.animation=None
        self.setWindowOpacity(1.)

    def closeEvent(self,event):
        if getattr(self.manager,'closing',False):
            event.accept();return
        event.ignore()
        if self.layout_editing:self.manager.cancel_layout()
        else:self.animate(False)

    def mousePressEvent(self,event):
        x=event.position().x()*self.base_w/max(self.width(),1)
        y=event.position().y()*self.base_h/max(self.height(),1)
        if self.layout_editing:event.accept();return
        if event.button()==Qt.LeftButton and (y<42 or event.modifiers()&Qt.AltModifier):
            if self.animation:
                self.animation.stop();self.animation.deleteLater();self.animation=None;self.setWindowOpacity(1.)
            self.drag_origin=event.globalPosition().toPoint()
            self.drag_start=self.pos()
            self.setCursor(Qt.ClosedHandCursor);event.accept();return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.drag_origin is not None:
            self.move(self.drag_start+event.globalPosition().toPoint()-self.drag_origin)
            event.accept();return
        if event.position().y()*self.base_h/max(self.height(),1)<42:
            self.setCursor(Qt.OpenHandCursor)
        else:self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        if self.drag_origin is not None and event.button()==Qt.LeftButton:
            self.drag_origin=self.drag_start=None;self.unsetCursor()
            self.manager.moved(self.kind,self)
            event.accept();return
        super().mouseReleaseEvent(event)


class CurrentWidget(OverlayWindow):
    def __init__(self,manager):
        super().__init__('current',manager)
        self.track=Track()
        self.old=None;self.transition=0.
        self.angle=0.;self.tick_time=time.monotonic()

    def set_track(self,track):
        if track.ident!=self.track.ident:
            self.old=self.track;self.transition=time.monotonic()
        self.track=track
        self.update()

    def advance(self):
        now=time.monotonic();delta=min(.12,now-self.tick_time);self.tick_time=now
        if self.track.playing:self.angle=(self.angle+delta*95.)%360
        if self.old and now-self.transition>=.42:self.old=None
        if self.isVisible():self.update()

    def draw_face(self,p,track):
        self.text(p,'ОТ '+track.viewer if track.viewer else ('ПАУЗА' if track.ident else 'ОЖИДАНИЕ ТРЕКА'),(228,64,244,36),21,self.accent,True)
        d=timecode(track.position)+' / '+timecode(track.duration) if track.ident else '--:-- / --:--'
        self.text(p,d,(480,65,136,35),18,self.muted,True,Qt.AlignRight|Qt.AlignVCenter)
        self.text(p,track.title,(227,98,405,51),34,QColor('#f0f5ef'),True)
        p.setPen(Qt.NoPen);p.setBrush(QColor('#0a1009'))
        p.drawRoundedRect(QRectF(228,156,384,12),3,3)
        progress=track.position/track.duration if track.duration else 0
        if progress>0:
            gradient=QLinearGradient(228,0,612,0)
            gradient.setColorAt(0,self.muted);gradient.setColorAt(1,self.accent);p.setBrush(gradient)
            p.drawRoundedRect(QRectF(228,156,384*min(1,max(0,progress)),12),3,3)
        status='▶ ВОСПРОИЗВЕДЕНИЕ' if track.playing else ('Ⅱ ПАУЗА' if track.ident else '')
        self.text(p,status,(230,172,382,24),13,self.muted,True)

    def paint_cartridge(self,p,track):
        self.paint_shell(p)
        rotor=self.pixmap('rotor')
        p.save();p.translate(120,118);p.rotate(self.angle)
        if not rotor.isNull():
            p.drawPixmap(QRectF(-80,-80,160,160),rotor,QRectF(rotor.rect()))
        else:
            g=QLinearGradient(-80,-80,80,80);g.setColorAt(0,self.muted);g.setColorAt(.5,QColor('#cdd4db'));g.setColorAt(1,self.panel)
            p.setBrush(g);p.setPen(QPen(self.accent,2));p.drawEllipse(QRectF(-79,-79,158,158))
            for radius in (58,53,37):p.setBrush(Qt.NoBrush);p.setPen(QPen(self.panel,2));p.drawEllipse(QRectF(-radius,-radius,2*radius,2*radius))
            p.drawLine(18,18,59,59)
        p.restore()
        hub=self.pixmap('hub')
        if not hub.isNull():p.drawPixmap(QRectF(80,78,80,80),hub,QRectF(hub.rect()))
        else:
            p.setPen(QPen(self.muted,2));p.setBrush(QColor('#0b0f10'));p.drawEllipse(QRectF(101,99,38,38))
        self.draw_face(p,track)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing);p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.scale(self.width()/self.base_w,self.height()/self.base_h)
        p.setClipRect(QRectF(0,0,self.base_w,self.base_h))
        if self.old:
            t=max(0.,min(1.,(time.monotonic()-self.transition)/.42))
            # Outgoing cartridge slides fully into the left edge, then the new one enters.
            if t<.5:
                p.translate(-self.base_w*(2*t)**2,0);self.paint_cartridge(p,self.old)
            else:
                p.translate(-self.base_w*(2-2*t)**3,0);self.paint_cartridge(p,self.track)
        else:self.paint_cartridge(p,self.track)
        p.end()


class QueueWidget(OverlayWindow):
    def __init__(self,manager):
        super().__init__('queue',manager)
        self.rows=()
    def set_rows(self,rows):
        if rows!=self.rows:self.rows=rows;self.update()
    def paint_content(self,p):
        self.text(p,'ДАЛЕЕ  /  03',(337,17,171,33),18,bold=True,align=Qt.AlignCenter)
        if not self.rows:
            self.text(p,'Очередь пуста',(188,60,470,52),23,self.muted,True)
        for i,row in enumerate(self.rows):
            y=(60,104,148)[i]
            self.text(p,f'{i+1:02}',(118,y,42,44),22,bold=True)
            self.text(p,row.title,(188,y,258,23),21,bold=True)
            self.text(p,row.state or 'Готов',(188,y+23,258,16),12,self.muted)
            self.text(p,row.viewer,(458,y,130,44),18,self.muted,True)
            self.text(p,timecode(row.duration) if row.duration else '—',(599,y,63,44),17,self.accent,True,Qt.AlignRight|Qt.AlignVCenter)


class RatingWidget(OverlayWindow):
    def __init__(self,manager):
        super().__init__('rating',manager,interactive=True)
        self.target=None;self.latest=None;self.row=None
        self.values={key:None for key,_ in CRITERIA}
        self.text_enabled=True;self.editable=False;self.dirty=False;self.stale=False;self.active=0;self.note=''
        self.buttons={}
        for i,(key,label) in enumerate(CRITERIA):
            buttons=[]
            for score in range(1,7):
                b=QPushButton(str(score),self)
                b.setAccessibleName(f'{label}: {score} из 6')
                b.setCheckable(True)
                b.clicked.connect(lambda _,k=key,score=score,i=i:self.set_score(k,score,i))
                buttons.append(b)
            self.buttons[key]=buttons
        self.text_button=QPushButton('Текст: да',self);self.text_button.clicked.connect(self.toggle_text)
        self.save_button=QPushButton('Сохранить',self);self.save_button.clicked.connect(self.save)
        for i in range(1,7):
            shortcut=QShortcut(QKeySequence(str(i)),self);shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda score=i:self.key_score(score))
        for key,delta in ((Qt.Key_Up,-1),(Qt.Key_Down,1)):
            shortcut=QShortcut(QKeySequence(key),self);shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda d=delta:self.advance_row(d))
        shortcut=QShortcut(QKeySequence(Qt.Key_Return),self);shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self.save)
        self.update_style();self.layout_controls()

    def layout_controls(self):
        if not hasattr(self,'buttons'):return
        for i,(key,_) in enumerate(CRITERIA):
            for j,b in enumerate(self.buttons[key]):
                b.setGeometry(self.scaled(35+j*47,114+i*59,43,23))
        self.text_button.setGeometry(self.scaled(233,24,91,32))
        self.save_button.setGeometry(self.scaled(34,439,282,41))
        self.update_style()

    def update_style(self):
        if not hasattr(self,'buttons'):return
        accent=self.accent.name();muted=self.muted.name();bg=self.panel.name()
        font=max(9,round(12*self.width()/self.base_w))
        style=f'''QPushButton {{ color:{muted}; background:rgba(7,11,12,195);border:1px solid {muted};border-radius:3px;font-size:{font}px;font-weight:600; }}
QPushButton:checked {{ color:#101416;background:{accent};border:1px solid {accent}; }}
QPushButton:hover,QPushButton:focus {{border:2px solid {accent};}}
QPushButton:disabled {{color:#464d49;border-color:#404847;background:#111719;}}
'''
        for buttons in self.buttons.values():
            for button in buttons:button.setStyleSheet(style)
        self.text_button.setStyleSheet(style);self.save_button.setStyleSheet(style+f'QPushButton:enabled{{color:#101416;background:{accent};font-weight:700;}}')
        self.sync()

    def set_target(self,target):
        self.latest=target
        if target==self.target:return
        if self.dirty:
            self.stale=True;self.note='Трек сменился · выбери новый';self.sync();return
        self.reload_target()

    def rating_changed(self):
        if self.dirty:
            self.stale=True
            self.note='Оценка изменена · обнови'
            self.sync()
        else:
            self.reload_target()

    def reload_target(self):
        self.target=self.latest;self.row=target_row(self.manager.owner.store,self.target)
        self.values,self.text_enabled,self.editable=rating_fields(self.row)
        self.editable=bool(self.row and self.editable)
        self.dirty=self.stale=False;self.active=0 if self.text_enabled else 1
        self.note='' if self.editable else ('Другой режим · основное окно' if self.row else 'Нет трека для оценки')
        self.sync()

    def layout_editing_changed(self):
        self.sync()

    def sync(self):
        if not hasattr(self,'buttons'):return
        for key,buttons in self.buttons.items():
            for i,b in enumerate(buttons,1):
                b.setChecked(self.values.get(key)==i)
                b.setEnabled(not self.layout_editing and self.editable and not self.stale and (key!='text' or self.text_enabled))
        self.text_button.setText('Текст: да' if self.text_enabled else 'Текст: нет')
        self.text_button.setEnabled(not self.layout_editing and self.editable and not self.stale)
        self.save_button.setText(('Обновить' if self.target==self.latest else 'Новый трек') if self.stale else 'Сохранить')
        self.save_button.setEnabled(not self.layout_editing and (self.stale or (self.dirty and self.editable and rating_total(self.values,self.text_enabled) is not None)))
        self.update()

    def set_score(self,key,score,index):
        if self.layout_editing or not self.editable or self.stale or key=='text' and not self.text_enabled:return
        self.values[key]=score;self.dirty=True;self.note=''
        self.active=index;self.advance_row(1,wrap=False);self.sync()

    def key_score(self,score):
        self.set_score(CRITERIA[self.active][0],score,self.active)

    def advance_row(self,delta,wrap=True):
        if self.layout_editing or not self.editable or self.stale:return
        for _ in range(5):
            n=(self.active+delta)%5 if wrap else max(0,min(4,self.active+delta))
            self.active=n
            if n!=0 or self.text_enabled:break
        self.update()

    def toggle_text(self):
        if self.layout_editing or not self.editable or self.stale:return
        self.text_enabled=not self.text_enabled;self.dirty=True
        if not self.text_enabled and self.active==0:self.active=1
        self.sync()

    def save(self):
        if self.layout_editing:return
        if self.stale:
            self.dirty=False;self.reload_target();return
        if not self.dirty or not self.editable or rating_total(self.values,self.text_enabled) is None:return
        # The controller validates current identity again at click time, not just timer time.
        try:
            total=self.manager.save_rating(self.target,self.values,self.text_enabled)
        except ValueError as exc:
            self.note=str(exc);self.stale=True;self.sync();return
        self.dirty=False;self.note=f'Сохранено: {total}/66';self.sync()

    def paint_content(self,p):
        title=self.row['title'] if self.row else 'Оценка трека'
        self.text(p,title,(34,20,185,46),20,bold=True)
        for i,(key,label) in enumerate(CRITERIA):
            y=88+i*59
            if i==self.active and self.editable and not self.stale:
                p.setPen(QPen(self.accent,1));p.setBrush(Qt.NoBrush);p.drawRoundedRect(QRectF(28,y-4,294,53),4,4)
            self.text(p,label,(35,y,235,20),15,self.accent,True)
            value='—' if key=='text' and not self.text_enabled else str(self.values.get(key) or '—')+'/6'
            self.text(p,value,(270,y,46,20),15,self.muted,True,Qt.AlignRight|Qt.AlignVCenter)
        total=rating_total(self.values,self.text_enabled) if self.editable else None
        self.text(p,'ИТОГ',(34,410,135,25),18,bold=True)
        self.text(p,str(total if total is not None else '—')+'/66',(172,402,144,36),30,bold=True,align=Qt.AlignRight|Qt.AlignVCenter)
        self.text(p,self.note,(34,74,282,12),11,self.muted)
