import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from PySide6.QtWidgets import QApplication, QLineEdit
from queue_chat import Publisher, SERVICE, read_settings
from queue_chat_settings import QueueChatSettings


class MemoryCredentials:
    def __init__(self): self.values={}
    def set_password(self,service,account,value): self.values[service,account]=value
    def get_password(self,service,account): return self.values.get((service,account))
    def delete_password(self,service,account): self.values.pop((service,account))


class ChatQueueSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.profile=Path(self.temp.name)
        self.owner=SimpleNamespace(chat_queue=None)
        self.keys=MemoryCredentials()
        self.env=patch.dict(os.environ, {'TWITCHTUNE_QUEUE_URL':'','TWITCHTUNE_QUEUE_WRITE_TOKEN':''})
        self.env.start()
        self.widget=QueueChatSettings(self.owner,self.profile,credentials=self.keys)
        self.endpoint='https://queue.test.invalid'
        self.token='synthetic-key-'+'x'*32
    def tearDown(self):
        self.widget.timer.stop()
        self.widget.close()
        self.widget.deleteLater()
        self.env.stop()
        self.temp.cleanup()
    def test_enable_is_opt_in_and_password_never_persisted(self):
        self.assertFalse(self.widget.enabled.isChecked())
        self.assertEqual(self.widget.token.echoMode(),QLineEdit.Password)
        self.assertIsNone(Publisher.configured(None,self.profile))
        self.widget.endpoint.setText(self.endpoint)
        self.widget.token.setText(self.token)
        self.widget.enabled.setChecked(True)
        self.widget.apply()
        self.assertEqual(read_settings(self.profile),{'endpoint':self.endpoint,'enabled':True})
        self.assertEqual(self.keys.get_password(SERVICE,self.endpoint),self.token)
        self.assertNotIn(self.token,(self.profile/'chat_queue.json').read_text())
        self.assertEqual(self.widget.token.text(),'')
        self.assertIn('перезапуск',self.widget.status.text())
        self.widget.apply()  # empty password preserves credential
        self.assertEqual(self.keys.get_password(SERVICE,self.endpoint),self.token)
        self.widget.enabled.setChecked(False)
        self.owner.chat_queue=Mock()
        self.widget.apply()
        self.assertFalse(read_settings(self.profile)['enabled'])
        self.assertIsNone(self.owner.chat_queue)
        self.assertIsNone(Publisher.configured(None,self.profile))
        self.widget.clear()
        self.assertIsNone(self.keys.get_password(SERVICE,self.endpoint))
        self.assertEqual(read_settings(self.profile),{'endpoint':'','enabled':False})
    def test_invalid_settings_rejected_and_key_not_logged(self):
        self.widget.enabled.setChecked(True)
        self.widget.endpoint.setText('http://queue.test.invalid')
        self.widget.token.setText(self.token)
        self.widget.apply()
        self.assertFalse((self.profile/'chat_queue.json').exists())
        self.assertEqual(self.keys.values,{})
        self.assertNotIn(self.token,self.widget.notice.text())
    def test_existing_config_and_runtime_status(self):
        (self.profile/'chat_queue.json').write_text(json.dumps({'endpoint':self.endpoint}))
        self.assertTrue(read_settings(self.profile)['enabled'])
        owner=SimpleNamespace(chat_queue=SimpleNamespace(status='Подключено · очередь синхронизируется'))
        widget=QueueChatSettings(owner,self.profile,credentials=self.keys)
        try:
            self.assertTrue(widget.enabled.isChecked())
            self.assertEqual(widget.endpoint.text(),self.endpoint)
            self.assertIn('Подключено',widget.status.text())
            self.assertEqual(widget.token.text(),'')
        finally: widget.timer.stop();widget.close()
    def test_corrupted_settings_and_env_override_fail_closed(self):
        (self.profile/'chat_queue.json').write_text('[]')
        self.assertIsNone(Publisher.configured(None,self.profile))
        with patch.dict(os.environ,{'TWITCHTUNE_QUEUE_URL':self.endpoint,'TWITCHTUNE_QUEUE_WRITE_TOKEN':self.token}):
            widget=QueueChatSettings(self.owner,self.profile,credentials=self.keys)
            try:
                self.assertFalse(widget.apply_button.isEnabled())
                self.assertFalse(widget.disable_button.isEnabled())
                self.assertEqual(widget.token.text(),'')
            finally: widget.timer.stop();widget.close()


if __name__=='__main__': unittest.main()
