import unittest
from unittest.mock import patch
from pathlib import Path
import sync_panel as s
class Stub:
 def __init__(self,unchanged=False,lose_commit=False,fail_file=False):self.current=None;self.unchanged=unchanged;self.lose_commit=lose_commit;self.fail_file=fail_file;self.calls=[]
 def call(self,action,body=None,**kw):
  self.calls.append(action)
  if action=='status':return {'current':self.current,'previous':None}
  if action=='begin':return {'unchanged':self.unchanged}
  if action=='file' and self.fail_file:raise RuntimeError('network unavailable')
  if action=='commit':
   self.current='a'*64
   if self.lose_commit:raise RuntimeError('response lost')
  return {'ok':True}
class SyncTests(unittest.TestCase):
 def run_sync(self,client):
  with patch.object(s,'make_manifest',return_value={'id':'a'*64,'files':[{'name':'details.json'}]}),patch.object(Path,'read_bytes',return_value=b'{}'):
   return s.sync(Path('example'),client)
 def test_unchanged_no_upload(self):
  c=Stub(unchanged=True);self.assertEqual(self.run_sync(c)['filesSent'],0);self.assertNotIn('file',c.calls)
 def test_lost_commit_confirmed_by_status(self):self.assertEqual(self.run_sync(Stub(lose_commit=True))['state'],'synchronized')
 def test_incomplete_never_promoted(self):
  c=Stub(fail_file=True)
  with self.assertRaises(RuntimeError):self.run_sync(c)
  self.assertNotIn('commit',c.calls)
 def test_endpoint_no_plain_http_in_production(self):
  with self.assertRaises(ValueError):s.Endpoint('http://example.org/internal/thermal-sync','a'*64)
 def test_endpoint_no_embedded_credentials(self):
  with self.assertRaises(ValueError):s.Endpoint('https://user:pass@example.org/internal/thermal-sync','a'*64)
 def test_key_required(self):
  with self.assertRaises(ValueError):s.Endpoint('https://example.org/internal/thermal-sync','')
