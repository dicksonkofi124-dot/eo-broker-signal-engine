import asyncio
from collections import deque
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import socket
import tempfile
import unittest
from types import SimpleNamespace
from v3_broker_observation import OfflineHooks, OfflineSocket, replay_class
from v3_identity_export import IdentityExporter
from v3_identity_telemetry import OfflineSessionTrace

SOURCE = os.environ.get('EO_BROKER_AUDIT_SOURCE')

class Clock:
    t = 1800000000.0
    def __call__(self): return self.t
    def now(self, tz): return datetime.fromtimestamp(self.t, tz)

class ReplayTests(unittest.TestCase):
    def setUp(self):
        if not SOURCE: self.fail('EO_BROKER_AUDIT_SOURCE must name the pinned broker.py')
        self.clock = Clock(); self.v1 = []; self.archive = []
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        path = str(Path(self.tmp.name).resolve() / 'eo-identity-v2.sock')
        os.chmod(self.tmp.name, 0o700)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); self.addCleanup(self.sock.close)
        self.sock.bind(path); os.chmod(path, 0o600); self.sock.setblocking(False)
        self.exporter = IdentityExporter(path, clock=self.clock); self.addCleanup(self.exporter.shutdown)
        self.assertTrue(self.exporter.enabled)
        self.trace = OfflineSessionTrace(self.exporter.epoch)
        self.hooks = OfflineHooks(self.exporter,self.clock)
        async def sleep(_):
            self.clock.t += 1; self.feed.is_running = False
        self.cls = replay_class(SOURCE, dict(datetime=SimpleNamespace(now=self.clock.now),timezone=timezone,
            json=json, logger=logging.getLogger('fixture'), PRICE_MAX=1.18,PRICE_MIN=1.0,ASSET_ID=0,ASSET_AUTO=True,
            MAX_PRICE_JUMP=.05,JUMP_ACCEPT_AFTER=8,_archive_tick=lambda *a:self.archive.append(a),
            _shadow_export=SimpleNamespace(emit=lambda *a:self.v1.append(a)), asyncio=SimpleNamespace(sleep=sleep)))
        self.feed = self.cls(); self.feed.__dict__.update(_offline_hooks=self.hooks, latest_price=None,last_update_at=None,
            _ever_had_price=False,_pending_jump=[],price_buffer=deque(maxlen=20),history=deque(maxlen=1860),
            _auto_id=None,_candidates={},_seen_ticks={},_cand_logged_at=0,_frames_seen=0,_last_sample_ts=None,is_running=True)
        self.ws = OfflineSocket(); self.feed._on_ws(self.ws)
    def bind(self, aid=142, ws=None):
        self.assertTrue(self.hooks.call('bind',ws or self.ws,aid))
    def frames(self):
        result=[]
        while True:
            try: m=json.loads(self.sock.recv(4096))
            except BlockingIOError: break
            result.append(m); self.assertTrue(self.trace.ingest(m,self.clock()))
        return result
    def row(self,aid=142):
        return dict(id=aid,name='EUR / USD' if aid==142 else 'EUR / USD (OTC)',symbol='EURUSD',digits=6,asset_type=1,asset_groups=[4],is_active=1,is_visible=True,private='do not transmit')
    def metadata(self,aid=142,ws=None):
        (ws or self.ws).frame(json.dumps(dict(action='assets',message={'assets':[self.row(aid)]})))
    def tick(self,aid=142,price=1.08,ws=None):
        (ws or self.ws).frame(json.dumps(dict(action='candles',message={'assetId':aid,'candles':[{'tf':0,'v':[price]}]})))
    def test_no_implicit_selection(self):
        self.metadata(); self.tick(); self.assertEqual(self.frames(),[]); self.assertEqual(len(self.v1),1)
    def test_regular_and_sample(self):
        self.bind(); self.metadata(); self.tick(); events=self.frames()
        self.assertEqual([e['kind'] for e in events],['open','select','catalogue','tick'])
        self.assertNotIn('private',events[2]['rows'][0]); self.assertIsNotNone(self.trace.since)
        asyncio.run(self.feed._sampler_loop()); self.assertEqual(self.frames()[0]['kind'],'sample')
        self.assertEqual([e[0] for e in self.v1],['tick','sample'])
    def test_no_metadata_no_coverage(self):
        self.bind(); self.tick(); self.frames(); self.assertIsNone(self.trace.since)
    def test_otc_no_regular_coverage(self):
        self.bind(245); self.metadata(245); self.tick(245); self.frames(); self.assertIsNone(self.trace.since)
    def test_foreign_metadata_not_used(self):
        self.bind(); other=OfflineSocket(); self.feed._on_ws(other); self.metadata(ws=other); self.tick(); self.frames(); self.assertIsNone(self.trace.since)
    def test_foreign_accepted_tick_stops_research(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); other=OfflineSocket(); self.feed._on_ws(other); self.tick(ws=other)
        self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),2); self.assertEqual(self.frames(),[])
    def test_close_revokes(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); self.ws.close(); self.frames(); self.assertIsNone(self.trace.since)
    def test_reopen_does_not_inherit(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); self.ws.close(); self.frames(); other=OfflineSocket(); self.feed._on_ws(other); self.bind(ws=other); self.tick(ws=other); self.frames(); self.assertIsNone(self.trace.since)
    def test_rotation_requires_new_metadata(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); self.bind(245); self.feed._auto_id=245; self.tick(245); self.frames(); self.assertIsNone(self.trace.since)
    def test_rejected_jump_not_exported(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); self.tick(price=1.17); self.assertEqual(self.frames(),[]); self.assertEqual(len(self.v1),1)
    def test_bad_boolean_not_research_tick(self):
        self.bind(); self.metadata(); self.frames(); self.tick(price=True); self.assertTrue(self.hooks.failed)
    def test_invalid_metadata_isolated(self):
        self.bind(); self.ws.frame('{"action":"assets","message":{"assets":[{}]}}'); self.tick(); self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),1)
    def test_disabled_parity(self):
        self.feed._offline_hooks=None; self.tick(); asyncio.run(self.feed._sampler_loop()); self.assertEqual([e[0] for e in self.v1],['tick','sample']); self.assertEqual(self.frames(),[])
    def test_transport_failure_isolated(self):
        self.bind(); self.frames(); self.sock.close(); self.tick(); self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),1)
    def test_source_hash_guard(self):
        p=Path(self.tmp.name)/'changed.py'; p.write_text('pass'); self.assertRaises(ValueError,replay_class,p,{})
    def test_no_real_socket(self):
        self.assertRaises(TypeError,self.feed._on_ws,object())
    def test_dom_acceptance_stops_research(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); self.feed._accept_price(1.08001); self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),2)
    def test_stale_sample_not_emitted(self):
        self.bind(); self.metadata(); self.tick(); self.frames(); self.clock.t+=6; asyncio.run(self.feed._sampler_loop()); self.assertEqual(self.frames(),[]); self.assertEqual(len(self.v1),1)

if __name__=='__main__': unittest.main()
