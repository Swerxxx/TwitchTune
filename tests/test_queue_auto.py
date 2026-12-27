import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import hashlib
import json
import threading
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.request import urlopen
from urllib.parse import urlencode
from types import SimpleNamespace
from core import QueueStore
from queue_auto import Api, QueueError, SERVICE, SharedPublisher, read_mode, write_mode, snapshot_v2
from queue_auto_settings import AutoQueueSettings
from PySide6.QtWidgets import QApplication,QMessageBox
from queue_chat import save_settings


class Keys:
    def __init__(self):self.values={}
    def set_password(self,service,account,value):self.values[service,account]=value
    def get_password(self,service,account):return self.values.get((service,account))
    def delete_password(self,service,account):self.values.pop((service,account),None)


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.keys=Keys()
        self.api=Api('https://queue.test.invalid','101',self.keys)
        self.store=QueueStore(':memory:')
    def tearDown(self):
        self.store.db.close()
    def session(self):
        return {'channel_id':'101','access':'a'*64,'refresh':'b'*64,
                'access_expires':int(time.time()*1000)+600000,'refresh_expires':int(time.time()*1000)+3000000}
    def test_snapshot_identity_and_priority(self):
        a=self.store.add('https://youtu.be/12345678901',viewer='display',viewer_id='42',viewer_login='viewer')
        b=self.store.add('https://youtu.be/12345678902',viewer='other')
        self.store.update(a,title='Public artist',status='Играет');self.store.update(b,title='Manual title')
        self.assertEqual(snapshot_v2(self.store),[{'title':'Public artist','viewer':'42','state':'playing'},
                                                 {'title':'Manual title','viewer':'','state':'waiting'}])
    def test_pair_loopback_uses_independent_proof_and_grant_no_twitch_tokens(self):
        seen={};pair='c'*64;grant='d'*64
        def request(path,payload=None,key=None):
            if path=='/v2/pair/start':
                seen.update(payload)
                return {'pair':pair,'auth_url':'https://id.twitch.tv/oauth2/authorize?'+urlencode({
                        'scope':'openid','response_type':'code','redirect_uri':self.api.origin+'/v2/identity/callback'})}
            self.assertEqual(path,'/v2/pair/claim')
            self.assertEqual(payload['pair'],pair);self.assertEqual(payload['grant'],grant)
            self.assertEqual(hashlib.sha256(payload['verifier'].encode()).hexdigest(),seen['proof'])
            self.assertIsNone(key)
            return self.session()
        done=threading.Event()
        errors=[]
        def browser(url):
            def callback():
                try:
                    with urlopen('http://127.0.0.1:'+str(seen['port'])+'/queue-auth?pair='+pair+'&grant='+grant,timeout=3) as r:
                        self.assertEqual(r.status,200)
                except Exception as e:errors.append(str(e))
                finally:done.set()
            threading.Thread(target=callback,daemon=True).start()
            return True
        with patch.object(self.api,'request',side_effect=request):
            result=self.api.pair(threading.Event(),lambda _:None,open_browser=browser)
        self.assertTrue(done.wait(3));self.assertFalse(errors)
        self.assertEqual(result['channel_id'],'101')
        self.assertEqual(self.keys.get_password(SERVICE,self.api.account),'b'*64)
        self.assertEqual(set(seen),{'expected','proof','port'})
    def test_wrong_channel_and_bad_endpoint_rejected_without_storing(self):
        bad=self.session();bad['channel_id']='202'
        with self.assertRaises(QueueError):self.api.validate(bad)
        self.assertFalse(self.keys.values)
        with self.assertRaises(ValueError):Api('http://queue.test.invalid','101',self.keys)
    def test_refresh_scoped_key_and_revoke(self):
        self.api.save(self.session())
        with patch.object(self.api,'request',return_value=self.session()) as request:
            self.api.renew(self.api.saved())
            request.assert_called_once_with('/v2/session/refresh',key='b'*64)
        with patch.object(self.api,'request',return_value=None) as request:
            self.api.revoke();request.assert_called_once_with('/v2/session/revoke',key='b'*64)
        self.assertFalse(self.keys.values)
    def test_disabled_publisher_revokes_without_renewal(self):
        api=Mock();worker=SharedPublisher(self.store,api)
        worker.close(revoke=True);worker.start();worker.thread.join(3)
        api.saved.assert_not_called();api.renew.assert_not_called();api.revoke.assert_called_once()
    def test_forbidden_pilot_stops_without_retrying_or_forgetting_legacy(self):
        api=Mock();api.saved.return_value='b'*64
        api.renew.side_effect=QueueError(403)
        worker=SharedPublisher(self.store,api).start();worker.thread.join(3)
        self.assertFalse(worker.thread.is_alive())
        self.assertIn('не допущен',worker.status)
        api.renew.assert_called_once()
        api.pair.assert_not_called()
        api.forget.assert_not_called()

    def test_no_session_no_browser_on_background_start(self):
        api=Mock();api.saved.return_value=''
        worker=SharedPublisher(self.store,api).start();worker.thread.join(3)
        api.pair.assert_not_called();self.assertIn('подтвердить',worker.status)


class AutoSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.profile=Path(self.temp.name)
        self.owner=SimpleNamespace(store=Mock(),chat_queue=Mock(),auto_queue=None,chat_queue_settings=Mock())
    def tearDown(self):self.temp.cleanup()
    def test_optin_and_different_account_fail_closed(self):
        with patch('queue_auto_settings.service_origin',return_value='https://queue.test.invalid'):
            w=AutoQueueSettings(self.owner,self.profile)
        try:
            self.assertFalse(w.enable.isEnabled());self.assertFalse(read_mode(self.profile)['enabled'])
            w.after_login({'user_id':'101','login':'first'})
            self.assertTrue(w.enable.isEnabled())
            with patch.object(w,'start') as start, patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
                w.connect_clicked()
                start.assert_called_once_with(True)
            self.assertEqual(read_mode(self.profile),{'enabled':True,'channel_id':'101'})
            self.owner.chat_queue_settings.setEnabled.assert_not_called()
            self.owner.chat_queue.close.assert_not_called()
            with patch.object(w,'start') as start:
                w.before_login();w.after_login({'user_id':'202','login':'second'})
                start.assert_not_called()
            self.assertIn('Вход изменился',w.status.text())
        finally:w.timer.stop();w.deleteLater()
    def test_unconfigured_has_no_network_or_credentials(self):
        with patch('queue_auto_settings.service_origin',return_value=''):
            w=AutoQueueSettings(self.owner,self.profile)
        try:
            w.after_login({'user_id':'101','login':'first'})
            self.assertFalse(w.enable.isEnabled());self.assertIsNone(w.worker)
        finally:w.timer.stop();w.deleteLater()

if __name__=='__main__':unittest.main()
