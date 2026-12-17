import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch, Mock
from v3_identity_export import IdentityExporter, SOCKET_NAME, MAX_GENERATIONS, MODE
from v3_identity_telemetry import OfflineSessionTrace

T = 1000.0

def row(a=142, **extra):
    return dict(id=a, name='EUR / USD' if a==142 else 'EUR / USD (OTC)',
                symbol='EURUSD', digits=6, asset_type=1, asset_groups=[4],
                is_active=1, is_visible=True, **extra)

class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='eo-v2-', dir=os.path.realpath('/tmp'))
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, SOCKET_NAME)
        self.rx = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.rx.close)
        self.rx.bind(self.path)
        os.chmod(self.path, 0o600)
        self.rx.settimeout(.1)
        self.now = T
        self.tx = IdentityExporter(self.path, clock=lambda: self.now)
        self.addCleanup(self.tx.shutdown)
        self.assertTrue(self.tx.enabled)
        self.trace = OfflineSessionTrace(self.tx.epoch)

    def recv(self):
        msg = json.loads(self.rx.recv(4096))
        self.assertTrue(self.trace.ingest(msg, self.now))
        return msg

    def empty(self):
        with self.assertRaises(socket.timeout): self.rx.recv(4096)

    def open(self):
        c = self.tx.open(self.now)
        self.assertIsNotNone(c)
        self.assertEqual(self.recv()['connection'], c)
        return c

    def select(self, c, a=142):
        self.assertTrue(self.tx.select(c,self.now,a)); self.recv()

    def cat(self,c,a=142):
        self.assertTrue(self.tx.catalogue(c,self.now,[row(a,secret='not sent')])); return self.recv()

    def tick(self,c,a=142):
        self.assertTrue(self.tx.tick(c,self.now,a,1.07)); return self.recv()

    def begin(self,a=142):
        c=self.open(); self.select(c,a); self.cat(c,a); self.tick(c,a); return c

    def test_disabled_no_socket(self):
        with patch('v3_identity_export.socket.socket') as s:
            x=IdentityExporter(); self.assertFalse(x.enabled); self.assertIsNone(x.open(T)); s.assert_not_called()

    def test_wrong_v1_path(self):
        self.assertFalse(IdentityExporter(os.path.join(self.tmp.name,'feed.sock')).enabled)

    def test_relative(self): self.assertFalse(IdentityExporter(SOCKET_NAME).enabled)
    def test_missing(self): self.assertFalse(IdentityExporter(self.path+'x').enabled)
    def test_parent_permissions(self):
        os.chmod(self.tmp.name,0o755)
        try: self.assertFalse(IdentityExporter(self.path).enabled)
        finally: os.chmod(self.tmp.name,0o700)
    def test_socket_permissions(self):
        os.chmod(self.path,0o666); self.assertFalse(IdentityExporter(self.path).enabled)
    def test_regular_file(self):
        os.unlink(self.path); Path(self.path).touch(mode=0o600)
        self.assertFalse(IdentityExporter(self.path).enabled)
    def test_symlink(self):
        os.unlink(self.path); os.symlink('/dev/null',self.path)
        self.assertFalse(IdentityExporter(self.path).enabled)
    def test_regular(self):
        self.begin(); self.assertTrue(self.trace.covers(T,T,T)); self.assertEqual(self.tx.sequence,4)
        self.assertEqual(self.tx.status()['mode'],MODE); self.assertFalse(self.tx.status()['live_binding_allowed']); self.assertFalse(self.tx.status()['deployment_authorized'])
    def test_sanitized(self):
        c=self.open(); self.select(c); msg=self.cat(c)
        self.assertEqual(msg['rows'],[row()]); self.assertFalse(msg['complete'])
    def test_otc(self): self.begin(245); self.assertFalse(self.trace.covers(T,T,T))
    def test_sample(self):
        c=self.begin(); self.now+=1; self.assertTrue(self.tx.sample(c,self.now,142,1.07,T)); self.recv()
        self.assertFalse(self.trace.covers(T,self.now,self.now))
    def test_wrong_sample(self):
        c=self.begin(); self.assertFalse(self.tx.sample(c,T,142,1.071,T)); self.assertFalse(self.tx.enabled); self.empty()
    def test_wrong_tick(self):
        c=self.begin(); self.assertFalse(self.tx.tick(c,T,245,1.07)); self.assertEqual(self.tx.dropped,1); self.empty()
    def test_close_reopen(self):
        c=self.begin(); self.now+=1; self.assertTrue(self.tx.close(c,self.now)); self.recv(); d=self.open(); self.assertNotEqual(c,d)
        self.select(d); self.tick(d); self.assertIsNone(self.trace.since)
    def test_old_generation(self):
        c=self.begin(); self.assertTrue(self.tx.close(c,T)); self.recv(); self.open(); self.assertFalse(self.tx.catalogue(c,T,[row()])); self.empty()
    def test_open_while_open(self):
        self.begin(); self.assertIsNone(self.tx.open(T)); self.assertFalse(self.tx.enabled)
    def test_generation_limit(self):
        self.tx.generations=MAX_GENERATIONS; self.assertIsNone(self.tx.open(T)); self.empty()
    def test_selection_change(self):
        c=self.begin(); self.select(c,245); self.select(c); self.tick(c); self.assertIsNone(self.trace.since)
    def test_metadata_expiry(self):
        c=self.begin()
        for i in range(1,121): self.now=T+i; self.tick(c)
        self.assertIsNone(self.trace.since)
    def test_610_second_transport_continuity(self):
        c=self.begin()
        for i in range(1,611):
            self.now=T+i
            if i%60==0:self.cat(c)
            self.tick(c)
        self.assertTrue(self.trace.covers(T,T+610,T+610)); self.assertFalse(self.trace.covers(T,T+611,T+610))
    def test_invalid_metadata(self):
        c=self.begin(); r=row(); r['name']='wrong'; self.assertFalse(self.tx.catalogue(c,T,[r])); self.empty()
    def test_oversized_catalogue(self):
        c=self.begin(); self.assertFalse(self.tx.catalogue(c,T,[{'id':i+1000} for i in range(2049)])); self.empty()
    def test_future(self):
        c=self.begin(); self.assertFalse(self.tx.tick(c,T+1,142,1.07)); self.empty()
    def test_old_observation(self):
        c=self.begin(); self.now=T+3; self.assertFalse(self.tx.tick(c,T,142,1.07)); self.empty()
    def test_clock_reversal(self):
        c=self.begin(); self.now=T-1; self.assertFalse(self.tx.tick(c,self.now,142,1.07)); self.empty()
    def test_receiver_gone(self):
        c=self.begin(); self.rx.close(); os.unlink(self.path)
        self.assertFalse(self.tx.tick(c,T,142,1.07)); self.assertFalse(self.tx.enabled)
        self.assertFalse(self.trace.covers(T,T,T+6))
    def test_send_would_block(self):
        c=self.begin(); real=self.tx.sock; mock=Mock(); mock.send.side_effect=BlockingIOError(); self.tx.sock=mock
        try:
            self.assertFalse(self.tx.tick(c,T,142,1.07)); self.assertFalse(self.tx.enabled); mock.close.assert_called_once()
            self.assertFalse(self.tx.tick(c,T,142,1.07)); mock.send.assert_called_once()
        finally: real.close()
    def test_short_send(self):
        c=self.begin(); real=self.tx.sock; mock=Mock(); mock.send.return_value=1; self.tx.sock=mock
        try: self.assertFalse(self.tx.tick(c,T,142,1.07)); self.assertEqual(self.tx.dropped,1)
        finally: real.close()
    def test_shutdown(self):
        c=self.begin(); self.tx.shutdown(); self.tx.shutdown(); self.assertFalse(self.tx.tick(c,T,142,1.07)); self.empty()
    def test_new_epoch(self):
        x=IdentityExporter(self.path,clock=lambda:self.now)
        try: self.assertTrue(x.enabled); self.assertNotEqual(x.epoch,self.tx.epoch); self.assertEqual(x.sequence,0)
        finally:x.shutdown()

if __name__=='__main__': unittest.main()
