import os
import threading
import time
import unittest
from unittest.mock import patch
from core import QueueStore
from queue_chat import Publisher, snapshot, public_title, _NoRedirect


class QueueChat(unittest.TestCase):
    def setUp(self):
        self.q = QueueStore(':memory:')
        self.add = lambda n, **kw: self.q.add('https://youtu.be/'+str(n).zfill(11), **kw)
    def tearDown(self):
        self.q.db.close()

    def test_projection_follows_store_order_move_current_rating_removal(self):
        a = self.add(1, viewer='Display', viewer_id='12345', viewer_login='MixedName')
        b = self.add(2, viewer='MixedName impostor')
        self.q.update(a, title='Первый'); self.q.update(b, title='Второй')
        self.assertEqual(snapshot(self.q), [dict(title='Первый',login='mixedname',state='waiting'),
                                           dict(title='Второй',login='',state='waiting')])
        self.q.move(b,-1)
        self.assertEqual([x['title'] for x in snapshot(self.q)], ['Второй','Первый'])
        self.q.update(b,status='Играет'); self.q.update(a,status='Ждёт оценки')
        self.assertEqual([x['state'] for x in snapshot(self.q)], ['playing','rating'])
        self.q.finish(b); self.assertEqual(snapshot(self.q)[0]['state'],'rating'); self.q.rate(b,4); self.q.delete(a); self.assertEqual(snapshot(self.q), [])

    def test_priority_and_album_match_desktop(self):
        ordinary=self.add(10); self.q.update(ordinary,title='Обычный')
        self.q.grant_vip('vip')
        vip=self.add(20,viewer='vip'); self.q.update(vip,title='VIP')
        donor=self.add(30,viewer='Donor',donation=dict(provider='test',account='test',event_key='evt',
                        amount=1,currency='RUB',created_at=1))
        self.q.update(donor,title='Донат')
        album,children=self.q.add_album(dict(url='https://music.yandex.ru/album/12',source='Яндекс Музыка',
                         title='Альбом',tracks=[dict(url='https://youtu.be/12345678901')]*2),'dummy')
        self.assertEqual(len(children),2)
        self.assertEqual([x['title'] for x in snapshot(self.q)],['Донат','VIP','Обычный','Альбом'])

    def test_privacy(self):
        for s in ('https://example.net/?secret=abc','name /tmp/private','C:\\Users\\joe','@someone',
                  '$(eval something)','www.example.net/foo','file:///D:/music'):
            self.assertEqual(public_title(s,'YouTube'),'Трек без названия')
        self.assertEqual(public_title('real private filename','Telegram'),'MP3')
        self.assertEqual(public_title('Name\nof\x00track','YouTube'),'Name of track')
        a=self.add(3,viewer='tg-secret'); self.q.update(a,title='Public')
        self.assertEqual(snapshot(self.q),[dict(title='Public',login='',state='waiting')])

    def test_config_off_and_redirects(self):
        for url in ('http://a','https://a/query?token=x','https://user@a','https://a:100','https://a/path'):
            self.assertIsNone(Publisher.from_env(self.q, {'TWITCHTUNE_QUEUE_URL':url,'TWITCHTUNE_QUEUE_WRITE_TOKEN':'t'*40}))
        self.assertIsNone(Publisher.from_env(self.q, {}))
        self.assertIsNone(_NoRedirect().redirect_request(None))

    def test_http_request_identifies_application_and_keeps_auth(self):
        with patch('queue_chat.build_opener') as make:
            opener=make.return_value
            opener.open.return_value.__enter__.return_value.status=204
            Publisher(None,'https://test.invalid/snapshot','synthetic-test-secret').post([])
            req=opener.open.call_args.args[0]
            self.assertEqual(req.get_header('User-agent'),'TwitchTune-QueuePublisher/1.0 (+https://github.com/Swerxxx/TwitchTune)')
            self.assertEqual(req.get_header('Content-type'),'application/json')
            self.assertEqual(req.get_header('Authorization'),'Bearer synthetic-test-secret')
            self.assertEqual(req.full_url,'https://test.invalid/snapshot')
            self.assertEqual(req.get_method(),'POST')
            self.assertEqual(opener.open.call_args.kwargs['timeout'],6)
            self.assertIsInstance(make.call_args.args[0],_NoRedirect)

    def test_heartbeat_and_recovery(self):
        p=Publisher(self.q, 'https://test.invalid/snapshot', 'unused-test-token')
        clock=[0.0]; calls=[]
        def wait(seconds):
            clock[0]+=seconds
            if clock[0]>132: p.close()
        def send(rows):
            calls.append(clock[0])
            if len(calls)==1: raise OSError('synthetic outage')
        with patch.object(p.changed,'wait',side_effect=wait), patch.object(p,'post',side_effect=send), patch('queue_chat.time.monotonic',side_effect=lambda:clock[0]):
            p._run()
        self.assertEqual(calls, [0.0,2.0,122.0])

    def test_background_initial_event_and_idle_dedupe(self):
        first,second,observed=threading.Event(),threading.Event(),[]
        def send(pub, rows):
            observed.append(rows); (first if len(observed)==1 else second).set()
        with patch.object(Publisher,'post',send):
            p=Publisher.from_env(self.q,{'TWITCHTUNE_QUEUE_URL':'https://queue.example',
                                         'TWITCHTUNE_QUEUE_WRITE_TOKEN':'x'*40})
            try:
                self.assertTrue(first.wait(2)); p.changed.set()
                time.sleep(.04); self.assertEqual(observed,[[]])
                self.add(4); p.changed.set(); self.assertTrue(second.wait(2))
                self.assertEqual(len(observed[1]),1)
            finally: p.close(); p.thread.join(2)
            self.assertFalse(p.thread.is_alive())

if __name__=='__main__': unittest.main()
