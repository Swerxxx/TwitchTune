"""Experimental, opt-in shared queue. Never sends the desktop Twitch OAuth tokens."""
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, build_opener
from queue_chat import _NoRedirect, public_title, normalize_endpoint

SERVICE = 'TwitchTune.SharedQueue'
ID = re.compile(r'[1-9]\d{0,19}', re.ASCII)
HEX = re.compile(r'[a-f0-9]{64}', re.ASCII)
UA = 'TwitchTune-QueuePublisher/2.0 (+https://github.com/Swerxxx/TwitchTune)'

class QueueError(Exception):
    def __init__(self,status=0):
        self.status=status
        super().__init__('Сервис очереди недоступен.' if status!=401 else 'Подтверждение Twitch истекло.')

def read_mode(profile):
    try:
        data=json.loads((profile/'chat_queue_auto.json').read_text(encoding='utf-8'))
        channel=data.get('channel_id','')
        if type(data.get('enabled')) is bool and isinstance(channel,str) and ID.fullmatch(channel):
            return {'enabled':data['enabled'],'channel_id':channel}
    except (ValueError,OSError,AttributeError,TypeError):
        pass
    return {'enabled':False,'channel_id':''}

def write_mode(profile,enabled,channel):
    if not ID.fullmatch(channel or ''):
        raise ValueError('Сначала войди в аккаунт Twitch.')
    profile.mkdir(parents=True,exist_ok=True)
    file=profile/'chat_queue_auto.json'
    temp=file.with_suffix('.tmp')
    temp.write_text(json.dumps({'enabled':bool(enabled),'channel_id':channel}),encoding='utf-8')
    temp.replace(file)

def snapshot_v2(store):
    with store.lock:
        rows=store.db.execute("""SELECT title,source,status,viewer_key FROM queue
        WHERE in_queue=1 AND status NOT IN ('Прослушано','Пропущено') ORDER BY position""").fetchall()
    result=[]
    for row in rows:
        k=row['viewer_key'] or ''
        # Only a verified Twitch identity, never a manually entered display name, can match !mytrack.
        user=k[7:] if k.startswith('twitch:') and ID.fullmatch(k[7:]) else ''
        result.append(dict(title=public_title(row['title'],row['source']), viewer=user,
                           state={'Играет':'playing','Ждёт оценки':'rating'}.get(row['status'],'waiting')))
    return result

class Api:
    def __init__(self,origin,channel,credentials=None):
        self.origin=normalize_endpoint(origin)
        if not ID.fullmatch(channel):raise ValueError('Некорректный аккаунт Twitch.')
        self.channel=channel
        if credentials is None:
            import keyring as credentials
        self.credentials=credentials
        self.account=self.origin+'|'+channel

    def request(self,path,payload=None,key=None):
        headers={'Content-Type':'application/json','User-Agent':UA}
        if key:headers['Authorization']='Bearer '+key
        req=Request(self.origin+path,method='POST',data=json.dumps(payload or {},separators=(',',':'),ensure_ascii=False).encode(),headers=headers)
        try:
            with build_opener(_NoRedirect()).open(req,timeout=8) as response:
                if response.status==204:return None
                if response.status!=200:raise QueueError(response.status)
                b=response.read(32769)
                if len(b)>32768:raise QueueError()
                return json.loads(b)
        except HTTPError as exc:
            code=exc.code
            exc.close()
            raise QueueError(code) from None
        except (URLError,ValueError,OSError):
            raise QueueError() from None

    def saved(self):
        try:return self.credentials.get_password(SERVICE,self.account) or ''
        except Exception:raise QueueError() from None

    def save(self,session):
        key=session.get('refresh','')
        if not HEX.fullmatch(key):raise QueueError()
        try:self.credentials.set_password(SERVICE,self.account,key)
        except Exception:raise QueueError() from None

    def forget(self):
        try:
            if self.saved():self.credentials.delete_password(SERVICE,self.account)
        except Exception:raise QueueError() from None

    def validate(self,session):
        if not isinstance(session,dict) or session.get('channel_id')!=self.channel:
            raise QueueError(401)
        if any(not isinstance(session.get(k),str) or not HEX.fullmatch(session[k]) for k in ('access','refresh')):
            raise QueueError()
        if type(session.get('access_expires')) is not int or type(session.get('refresh_expires')) is not int:
            raise QueueError()
        try:self.save(session)
        except QueueError:
            # A credential that cannot be kept safely must not remain active.
            try:self.request('/v2/session/revoke',key=session['refresh'])
            except QueueError:pass
            raise
        return session

    def renew(self,key):
        return self.validate(self.request('/v2/session/refresh',key=key))

    def revoke(self):
        key=self.saved()
        if not key:return
        try:self.request('/v2/session/revoke',key=key)
        except QueueError as exc:
            if exc.status!=401:raise
        self.forget()

    def pair(self,stop,status,open_browser=webbrowser.open):
        """Use a browser grant on the same machine and desktop proof; no Twitch token in the app."""
        verifier=secrets.token_hex(32)
        state={'pair':None,'grant':None}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass  # No authorization codes or loopback grant in logs.
            def setup(self):
                super().setup()
                self.connection.settimeout(2)
            def do_GET(self):
                u=urlsplit(self.path);q=parse_qs(u.query)
                pair=q.get('pair',[''])[0];grant=q.get('grant',[''])[0]
                ok=(self.headers.get('Host')=='127.0.0.1:'+str(self.server.server_address[1])
                    and u.path=='/queue-auth' and pair==state['pair'] and HEX.fullmatch(grant or '') and state['grant'] is None)
                if ok:state['grant']=grant
                self.send_response(200 if ok else 400)
                self.send_header('Content-Type','text/plain; charset=utf-8')
                self.send_header('Cache-Control','no-store');self.send_header('Referrer-Policy','no-referrer')
                self.end_headers()
                self.wfile.write(('Вернись в TwitchTune.' if ok else 'Неверное подтверждение.').encode())
        with HTTPServer(('127.0.0.1',0),Handler) as server:
            server.timeout=.25
            p=self.request('/v2/pair/start',{'expected':self.channel,'proof':hashlib.sha256(verifier.encode()).hexdigest(),'port':server.server_address[1]})
            if not isinstance(p,dict) or not isinstance(p.get('pair'),str) or not HEX.fullmatch(p['pair']):
                raise QueueError()
            u=urlsplit(p.get('auth_url',''))
            q=parse_qs(u.query)
            if (u.scheme!='https' or u.netloc!='id.twitch.tv' or u.path!='/oauth2/authorize' or q.get('scope')!=['openid'] or
                q.get('redirect_uri')!=[self.origin+'/v2/identity/callback'] or q.get('response_type')!=['code']):
                raise QueueError()
            state['pair']=p['pair']
            if stop.is_set():raise QueueError()
            status('Подтверди личность Twitch в браузере (без доступа к наградам)…')
            if not open_browser(u.geturl()):raise QueueError()
            deadline=time.monotonic()+9*60
            while not stop.is_set() and time.monotonic()<deadline and not state['grant']:
                server.handle_request()
            if stop.is_set() or not state['grant']:raise QueueError()
        return self.validate(self.request('/v2/pair/claim',{'pair':p['pair'],'verifier':verifier,'grant':state['grant']}))

class SharedPublisher:
    def __init__(self,store,api,*,interactive=False):
        self.store,self.api=store,api
        self.interactive=interactive
        self.stop_event,self.changed=threading.Event(),threading.Event()
        self.status='Подключение…'
        self.revoke_requested=False
        self.thread=threading.Thread(target=self._run,name='shared-chat-queue',daemon=True)

    def start(self):
        self.thread.start();return self

    def close(self,revoke=False):
        self.revoke_requested|=revoke
        self.stop_event.set();self.changed.set()

    def show(self,status):self.status=status

    def _run(self):
        session=None;seq=0;previous=None;deadline=0;backoff=2
        try:
            if self.stop_event.is_set():return
            key=self.api.saved()
            if key:
                while not self.stop_event.is_set():
                    try:
                        session=self.api.renew(key);backoff=2;break
                    except QueueError as exc:
                        if exc.status==403:
                            self.show('Канал пока не допущен к закрытому пилоту');return
                        if exc.status==401:
                            self.api.forget();break
                        self.show('Нет связи · повторная попытка')
                        self.stop_event.wait(backoff);backoff=min(backoff*2,60)
            if self.stop_event.is_set():return
            if not session:
                if not self.interactive:
                    self.show('Нужно подтвердить личность Twitch · нажми «Подключить»')
                    return
                session=self.api.pair(self.stop_event,self.show)
            while not self.stop_event.is_set():
                self.changed.clear()
                try:
                    if session['access_expires']<int(time.time()*1000)+60_000:
                        session=self.api.renew(session['refresh']);seq=0
                    rows=snapshot_v2(self.store)
                    now=time.monotonic()
                    if self.stop_event.is_set():break
                    if rows!=previous or now>=deadline:
                        seq+=1
                        self.api.request('/v2/snapshot',{'version':2,'seq':seq,'entries':rows},session['access'])
                        previous,deadline=rows,now+120
                        self.show('Подключено · общая очередь синхронизируется')
                    backoff=2
                    self.changed.wait(5)
                except (QueueError,sqlite3.Error) as exc:
                    if isinstance(exc,QueueError) and exc.status==403:
                        self.show('Канал пока не допущен к закрытому пилоту');return
                    if isinstance(exc,QueueError) and exc.status==401:
                        try:
                            session=self.api.renew(session['refresh']);seq=0;previous=None;continue
                        except QueueError as renew_error:
                            if renew_error.status==403:
                                self.show('Канал пока не допущен к закрытому пилоту');return
                            if renew_error.status==401:
                                self.api.forget();self.show('Сессия истекла · нажми «Подключить»');return
                    self.show('Нет связи · повторная попытка')
                    self.stop_event.wait(backoff);backoff=min(backoff*2,60)
        except QueueError as exc:
            self.show('Канал пока не допущен к закрытому пилоту' if exc.status==403 else 'Подключение не подтверждено · нажми «Подключить»')
        except (ValueError,OSError):
            self.show('Подключение не подтверждено · нажми «Подключить»')
        finally:
            if self.revoke_requested:
                try:self.api.revoke();self.show('Отключено · ключ отозван')
                except QueueError:self.show('Отключено · отзыв ключа не подтверждён')
