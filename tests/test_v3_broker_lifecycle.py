import asyncio
import ast
from collections import deque
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from v3_broker_lifecycle import LifecycleHooks, lifecycle_fixture_class, preview_source
from v3_broker_observation import OfflineSocket
from v3_identity_export import IdentityExporter
from v3_identity_telemetry import OfflineSessionTrace

SOURCE = os.getenv('EO_BROKER_AUDIT_SOURCE')

class Clock:
    t = 1800000000.
    def __call__(self): return self.t
    def now(self,tz): return datetime.fromtimestamp(self.t,tz)

class Emitter:
    def __init__(self): self.handlers={}; self.fail_event=None
    def on(self,name,fn):
        if name == self.fail_event: raise RuntimeError('fixture registration failure')
        self.handlers.setdefault(name,[]).append(fn)
    def fire(self,name,*args):
        for fn in self.handlers.get(name,[]): fn(*args)

class Page(Emitter):
    def __init__(self):
        super().__init__(); self.main_frame=object(); self.closed=False; self.reloads=0; self.gotos=0
    def is_closed(self): return self.closed
    async def goto(self,*a,**kw): self.gotos+=1; self.fire('framenavigated',self.main_frame)
    async def reload(self,*a,**kw): self.reloads+=1; self.fire('framenavigated',self.main_frame)
    def close(self): self.closed=True; self.fire('close',self)

class Context(Emitter):
    def __init__(self): super().__init__(); self.pages=[Page()]
    async def close(self): self.fire('close',self)
    async def new_page(self):
        p=Page(); self.pages.append(p); self.fire('page',p); return p

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SOURCE,'EO_BROKER_AUDIT_SOURCE required')
        self.clock=Clock(); self.v1=[]; self.archive=[]; self.contexts=[]; self.selections=[]
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        parent=Path(self.tmp.name).resolve(); parent.chmod(0o700); path=str(parent/'eo-identity-v2.sock')
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM); self.addCleanup(self.sock.close)
        self.sock.bind(path); os.chmod(path,0o600); self.sock.setblocking(False)
        self.exporter=IdentityExporter(path,clock=self.clock); self.addCleanup(self.exporter.shutdown)
        self.assertTrue(self.exporter.enabled); self.trace=OfflineSessionTrace(self.exporter.epoch)
        self.hooks=LifecycleHooks(self.exporter,self.clock)
        async def sleep(n):
            if getattr(self, "receive_before_sleep", False): self.received.extend(self.drain())
            self.clock.t+=n; self.feed.is_running=False
        async def launch(*a,**kw): c=Context(); self.contexts.append(c); return c
        async def noop(*a,**kw): pass
        async def select(p): self.selections.append(p); return False
        def create_task(coro): coro.close(); return SimpleNamespace(done=lambda:True)
        self.cls=lifecycle_fixture_class(SOURCE,dict(datetime=SimpleNamespace(now=self.clock.now),timezone=timezone,
            json=json,logger=logging.getLogger('fixture'),PRICE_MIN=1.,PRICE_MAX=1.18,ASSET_ID=0,ASSET_AUTO=True,
            MAX_PRICE_JUMP=.05,JUMP_ACCEPT_AFTER=8,_archive_tick=lambda *a:self.archive.append(a),
            _shadow_export=SimpleNamespace(emit=lambda *a:self.v1.append(a)),asyncio=SimpleNamespace(sleep=sleep,create_task=create_task),
            BROWSER_HEADLESS=False,BROWSER_ARGS=[],BROWSER_PATH='',BROWSER_CHANNEL='',USER_DATA_DIR='fixture',
            _viewport=lambda:{},PRICE_SOURCE='ws',time=SimpleNamespace(monotonic=self.clock),BROWSER_ENTRY_GRACE_SECONDS=120,
            BROWSER_HEALTH_CHECK_INTERVAL=30,PRICE_STALE_SECONDS=20,MAX_BROWSER_RESTARTS=3,MAX_RELOADS_BEFORE_RELAUNCH=2,
            _market_closed=lambda now:False,_select_favorite_eurusd=select))
        self.feed=self.cls(); self.feed.__dict__.update(_offline_lifecycle_observer=self.hooks,
            latest_price=None,last_update_at=None,_ever_had_price=False,_pending_jump=[],price_buffer=deque(maxlen=20),history=deque(maxlen=1860),
            _auto_id=None,_candidates={},_seen_ticks={},_cand_logged_at=0,_frames_seen=0,_last_sample_ts=None,is_running=True,
            context=None,page=None,playwright=SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch),stop=noop),
            _cancel_platform_entry=noop,_run_platform_entry=noop,_tasks=[],_restart_count=0,_reload_count=0,
            _waiting_logged_at=self.clock.now(timezone.utc))
        asyncio.run(self.feed._launch_browser()); self.ws=self.new_socket()
    def new_socket(self,page=None):
        w=OfflineSocket(); (page or self.feed.page).fire('websocket',w); return w
    def drain(self):
        out=[]
        while True:
            try: m=json.loads(self.sock.recv(4096))
            except BlockingIOError: break
            out.append(m); self.assertTrue(self.trace.ingest(m,self.clock()))
        return [m['kind'] for m in out]
    def metadata(self,w=None,aid=142):
        row=dict(id=aid,name='EUR / USD' if aid==142 else 'EUR / USD (OTC)',symbol='EURUSD',digits=6,asset_type=1,asset_groups=[4],is_active=1,is_visible=True)
        (w or self.ws).frame(json.dumps(dict(action='assets',message={'assets':[row]})))
    def tick(self,w=None,aid=142):
        (w or self.ws).frame(json.dumps(dict(action='candles',message={'assetId':aid,'candles':[{'tf':0,'v':[1.08]}]})))
    def bind(self,w=None,aid=142): self.assertTrue(self.hooks.call('bind',w or self.ws,aid))
    def active(self):
        self.bind(); self.metadata(); self.tick(); self.assertEqual(self.drain(),['open','select','catalogue','tick']); self.assertIsNotNone(self.trace.since)
    def test_regular(self):
        self.active(); asyncio.run(self.feed._sampler_loop()); self.assertEqual(self.drain(),['sample']); self.assertEqual([e[0] for e in self.v1],['tick','sample'])
    def test_no_implicit_binding(self):
        self.metadata(); self.tick(); self.assertEqual(self.drain(),[]); self.assertEqual(len(self.v1),1)
    def test_main_navigation(self):
        self.active(); self.feed.page.fire('framenavigated',self.feed.page.main_frame); self.assertEqual(self.drain(),['close']); self.assertIsNone(self.trace.since); self.assertFalse(self.hooks.call('bind',self.ws,142))
    def test_subframe_not_revoked(self):
        self.active(); self.feed.page.fire('framenavigated',object()); self.assertEqual(self.drain(),[]); self.assertIsNotNone(self.trace.since)
    def test_page_close(self):
        self.active(); self.feed.page.close(); self.assertEqual(self.drain(),['close']); self.assertIsNone(self.trace.since)
    def test_page_crash(self):
        self.active(); self.feed.page.fire('crash'); self.assertEqual(self.drain(),['close']); self.assertIsNone(self.trace.since)
    def test_context_close(self):
        self.active(); asyncio.run(self.feed.context.close()); self.assertEqual(self.drain(),['close']); self.assertIsNone(self.trace.since)
    def test_relaunch(self):
        self.active(); old=self.feed.context; asyncio.run(self.feed._launch_browser()); self.assertEqual(self.drain(),['close']); new=self.new_socket(); self.bind(new); self.metadata(new); self.tick(new); self.assertEqual(self.drain(),['open','select','catalogue','tick']); old.fire('close'); self.assertIsNotNone(self.trace.since)
    def test_old_context_new_page_ignored(self):
        old=self.feed.context; asyncio.run(self.feed._launch_browser()); p=asyncio.run(old.new_page()); w=self.new_socket(p); self.assertFalse(self.hooks.call('bind',w,142))
    def test_old_socket_late_accepted_tick(self):
        self.active(); self.feed.page.fire('framenavigated',self.feed.page.main_frame); self.drain(); new=self.new_socket(); self.bind(new); self.metadata(new); self.tick(new); self.drain(); self.tick(); self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),3)
    def test_foreign_page_tick(self):
        self.active(); p=asyncio.run(self.feed.context.new_page()); w=self.new_socket(p); self.tick(w); self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),2)
    def test_unrelated_page_close(self):
        self.active(); p=asyncio.run(self.feed.context.new_page()); p.close(); self.assertEqual(self.drain(),[]); self.assertIsNotNone(self.trace.since)
    def test_socket_error(self):
        self.active(); self.ws.handlers['socketerror'][0]('fixture'); self.assertEqual(self.drain(),['close']); self.assertIsNone(self.trace.since)
    def test_selection_reset(self):
        self.active(); self.hooks.call('selection_reset',self.feed.page); self.assertEqual(self.drain(),['close']); self.bind(); self.tick(); self.assertEqual(self.drain(),['open','select','tick']); self.assertIsNone(self.trace.since)
    def test_real_health_reload_path(self):
        self.active(); self.clock.t+=121; self.feed._browser_entry_deadline=0; self.feed._last_frame_at=0; self.receive_before_sleep=True; self.received=[]; asyncio.run(self.feed._health_monitor()); self.assertEqual(self.feed.page.reloads,1); self.assertEqual(self.received+self.drain(),['close']); self.assertEqual(len(self.selections),1); self.assertIsNone(self.trace.since)
    def test_real_health_selection_path(self):
        self.active(); self.clock.t+=121; self.feed._browser_entry_deadline=0; self.feed.last_update_at=self.clock.now(timezone.utc); self.feed._last_frame_at=self.clock.t+29; asyncio.run(self.feed._health_monitor()); self.assertEqual(len(self.selections),1); self.assertEqual(self.feed.page.reloads,0); self.assertEqual(self.drain(),['close'])
    def test_real_stop(self):
        self.active(); asyncio.run(self.feed.stop()); self.assertEqual(self.drain(),['close']); self.assertTrue(self.hooks.failed); self.assertFalse(self.exporter.enabled)
    def test_observer_registration_failure(self):
        p=Page(); p.fail_event='crash'; self.feed.context.fire('page',p); w=self.new_socket(p); self.tick(w); self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),1)
    def test_observer_exception_isolation(self):
        with patch.object(self.hooks,'call',side_effect=RuntimeError('fixture')): self.tick()
        self.assertTrue(self.hooks.failed); self.assertEqual(len(self.v1),1); self.assertIsNone(self.feed._offline_lifecycle_observer)
    def test_disabled_v1_parity(self):
        self.feed._offline_lifecycle_observer=None; asyncio.run(self.feed._launch_browser()); w=self.new_socket(); self.tick(w); asyncio.run(self.feed._sampler_loop()); self.assertEqual([e[0] for e in self.v1],['tick','sample']); self.assertEqual(self.drain(),[]); self.assertNotIn('close',w.handlers)
    def test_reused_socket_rejected(self):
        self.active(); self.ws.close(); self.drain(); self.feed.page.fire('websocket',self.ws); self.assertTrue(self.hooks.failed)
    def test_failed_close_does_not_interrupt_reload(self):
        self.active(); self.sock.close(); self.clock.t+=121; self.feed._browser_entry_deadline=0; self.feed._last_frame_at=0; asyncio.run(self.feed._health_monitor()); self.assertEqual(self.feed.page.reloads,1); self.assertTrue(self.hooks.failed); self.assertFalse(self.exporter.enabled)
    def test_registration_limit(self):
        with patch("v3_broker_lifecycle.MAX_REGISTRATIONS",1): self.new_socket()
        self.assertTrue(self.hooks.failed); self.tick(); self.assertEqual(len(self.v1),1)
    def test_sample_after_revocation_not_exported(self):
        self.active(); self.feed.page.fire("framenavigated",self.feed.page.main_frame); self.drain(); asyncio.run(self.feed._sampler_loop()); self.assertEqual(self.drain(),[]); self.assertEqual([e[0] for e in self.v1],["tick","sample"])
    def test_source_guard(self):
        p=Path(self.tmp.name)/'changed.py'; p.write_text('pass'); self.assertRaises(ValueError,preview_source,p)
    def test_protected_methods_unchanged(self):
        def index(source):
            return {n.name: ast.dump(n,include_attributes=False) for n in ast.walk(ast.parse(source)) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
        before=index(Path(SOURCE).read_text()); after=index(preview_source(SOURCE))
        for name in ("execution_loop","learning_loop","resolve_trades","_ens_gate_allows","gate_allows","_check_filters","_auto_enter_platform","_select_favorite_eurusd","broadcast_telegram"):
            self.assertEqual(before[name],after[name],name)
    def test_no_environment_activation(self):
        text=preview_source(SOURCE); self.assertNotIn('EO_IDENTITY_SOCKET',text); self.assertNotIn('import v3_broker_lifecycle',text); self.assertNotIn('LifecycleHooks(',text)

if __name__=='__main__': unittest.main()
