import asyncio
from collections import deque
from datetime import datetime, timezone, timedelta
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from v3_integrated_evidence import EvidenceJournal, IntegratedEvidence, DB_NAME, MODE
from v3_integrated_broker import components, composed_source
from v3_candidate_adapter import FrozenPredictor, ARTIFACT, features
from v3_identity_telemetry import event
from v3_logistic_attribution import OfflineLogisticAttribution
from v3_atomic_ensemble import AtomicEnsemblePreview
try:
    from tests import test_v3_broker_lifecycle as lifecycle
    from tests import test_v3_atomic_ensemble as atomic
except ImportError:
    import test_v3_broker_lifecycle as lifecycle
    import test_v3_atomic_ensemble as atomic

BROKER=os.environ.get('EO_BROKER_AUDIT_SOURCE')
ENSEMBLE=os.environ.get('EO_ENSEMBLE_AUDIT_SOURCE')
CANDIDATE=os.environ.get('EO_CANDIDATE_PACKAGE')
ANCHOR=1800000360

class JournalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name).resolve()/DB_NAME
        self.clock=lifecycle.Clock(); self.j=EvidenceJournal(self.path,ANCHOR,create=True,clock=self.clock)
        self.addCleanup(self.j.close)
    def reserve(self):
        self.clock.t=ANCHOR; self.assertTrue(self.j.reserve(ANCHOR,'execution_ensemble'))
    def record(self):
        self.reserve(); return self.j.commit(ANCHOR,'execution_ensemble',ANCHOR+300,1.08,{'mode':MODE})
    def test_reserve_durable(self):
        self.reserve(); self.j.close()
        with EvidenceJournal(self.path,ANCHOR,clock=self.clock) as j:
            self.assertFalse(j.reserve(ANCHOR,'execution_ensemble')); self.assertEqual(j.report()['missed'],1)
    def test_pending_void_on_reopen(self):
        ident=self.record(); self.j.close(); self.clock.t+=10
        with EvidenceJournal(self.path,ANCHOR,clock=self.clock) as j:
            self.assertEqual(j.db.execute('select id,status from outcomes').fetchone(),(ident,'VOID:restart'))
    def test_settlement_tie_and_no_duplicate(self):
        ident=self.record(); self.clock.t+=303
        self.j.settle(ident,ANCHOR+300,1.08,[(ANCHOR+299,1.081),(ANCHOR+301,1.080001)])
        self.assertEqual(self.j.db.execute('select sample_at,label from outcomes').fetchone(),(ANCHOR+301,-1))
        with self.assertRaises(sqlite3.IntegrityError): self.j.settle(ident,ANCHOR+300,1.08,[])
    def test_lock_and_existing_file(self):
        with self.assertRaises(BlockingIOError): EvidenceJournal(self.path,ANCHOR,clock=self.clock)
        with self.assertRaises(BlockingIOError): EvidenceJournal(self.path,ANCHOR,create=True,clock=self.clock)
    def test_epoch_replay(self):
        self.j.claim_epoch('a'*32)
        with self.assertRaises(sqlite3.IntegrityError):self.j.claim_epoch('a'*32)
    def test_wrong_path(self):
        with self.assertRaises(ValueError): EvidenceJournal(self.path.with_name('shadow.sqlite3'),ANCHOR,create=True,clock=self.clock)
    def test_clock_reversal(self):
        self.record(); self.clock.t-=1
        with self.assertRaises(ValueError):self.j.void_all('clock')
        self.j.close()
        with self.assertRaises(ValueError): EvidenceJournal(self.path,ANCHOR,clock=self.clock)
    def test_abrupt_process_exit(self):
        self.j.close()
        code='''from v3_integrated_evidence import EvidenceJournal\nimport os,sys\na=int(sys.argv[2]);j=EvidenceJournal(sys.argv[1],a,clock=lambda:a)\nj.reserve(a,"execution_ensemble");j.commit(a,"execution_ensemble",a+300,1.08,{"mode":"fixture"})\nos._exit(23)'''
        p=subprocess.run([sys.executable,'-c',code,str(self.path),str(ANCHOR)],capture_output=True)
        self.assertEqual(p.returncode,23,p.stderr.decode())
        self.clock.t=ANCHOR+10
        with EvidenceJournal(self.path,ANCHOR,clock=self.clock) as j:
            self.assertEqual(j.report()['outcomes'],{'VOID:restart':1})
    def test_reject_wrong_settlement_entry_or_due(self):
        ident=self.record(); self.clock.t+=303
        for due,entry in ((ANCHOR+301,1.08),(ANCHOR+300,1.09)):
            with self.assertRaises(ValueError): self.j.settle(ident,due,entry,[])
        self.assertEqual(self.j.report()['pending'],1)
    def test_reject_future_invalid_and_conflicting_samples(self):
        ident=self.record(); self.clock.t+=303
        for samples in ([(ANCHOR+304,1.08)],[(ANCHOR+300,float('nan'))],[(ANCHOR+300,1.08),(ANCHOR+300,1.09)]):
            with self.assertRaises(ValueError): self.j.settle(ident,ANCHOR+300,1.08,samples)
        self.assertEqual(self.j.report()['pending'],1)
    def test_reject_unknown_purpose(self):
        self.clock.t=ANCHOR
        with self.assertRaises(ValueError):self.j.reserve(ANCHOR,'unverified')
        self.assertEqual(self.j.report()['attempted'],0)
    def test_reject_late_and_unreserved(self):
        self.clock.t=ANCHOR
        with self.assertRaises(ValueError): self.j.commit(ANCHOR,'x',ANCHOR+300,1.08,{})
        self.clock.t+=2
        with self.assertRaises(ValueError): self.j.reserve(ANCHOR,'x')

class IntegratedTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(BROKER and ENSEMBLE and CANDIDATE,'audited source and candidate package required')
        self.base=lifecycle.LifecycleTests('test_regular'); self.base.setUp(); self.addCleanup(self.base.doCleanups)
        self.clock=self.base.clock
        self.j=EvidenceJournal(Path(self.base.tmp.name).resolve()/DB_NAME,ANCHOR,create=True,clock=self.clock);self.addCleanup(self.j.close)
        self.e=IntegratedEvidence(self.j,self.base.exporter.epoch,FrozenPredictor(Path(CANDIDATE)/'registry'/(ARTIFACT+'.json')))
        self.feed=self.base.feed
        self.bot=None
        async def sleep(_):self.bot.is_running=False
        def forbidden(*a,**k):raise AssertionError('unexpected publication')
        bg=dict(EDGE_MODE='fixed',ALLOWED_UTC_HOURS=[],SIGNAL_GATE='strict',BREAKEVEN=1/1.85,
            SEQUENCE_LENGTH=20,SIGNAL_TEST_MODE=False,TEST_INTERVAL_SECONDS=60,
            logger=logging.getLogger('integrated-fixture'),time=SimpleNamespace(monotonic=self.clock),
            datetime=SimpleNamespace(now=lambda tz=None:datetime.fromtimestamp(self.clock.t,tz)),
            asyncio=SimpleNamespace(sleep=sleep),broadcast_telegram=forbidden,format_signal=forbidden,
            LEARNING_SAMPLE_SECONDS=5,SAMPLE_BUFFER_MAX=3000)
        fc,bc,ns=components(BROKER,self.feed._on_frame.__globals__,bg)
        self.feed.__class__=fc; self.ns=ns; self.bot=bc();self.bot.__dict__.update(
            jarvis=ns['JarvisLearningModule'](),ensemble=AtomicEnsemblePreview(ENSEMBLE),
            is_running=True,trading_unlocked=True,feed=self.feed,_integrated_evidence=self.e,
            last_signal_time=datetime.fromtimestamp(self.clock.t)-timedelta(hours=1),
            last_ai_status_log_at=self.clock.t,_ens_gate_status=lambda:'blocked',_ens_gate_allows=lambda:False,
            _ens_pending=deque(),_ens_resolve=lambda *a:None,sample_buffer=[],log_trade=forbidden)
        self.o=OfflineLogisticAttribution(self.bot.jarvis.model,'5m',self.clock,self.clock)
        self.bot.jarvis.model._offline_logistic_observer=self.o
        tracker=ns['HorizonTracker']('5m',300,300,.00005); tracker.model=self.bot.jarvis.model
        self.bot.trackers=[tracker]
        self.base.bind();self.base.metadata();self.drain()
    def drain(self):
        while True:
            try:m=json.loads(self.base.sock.recv(4096))
            except BlockingIOError:break
            self.assertTrue(self.e.ingest(m),self.e.trace.reason)
    def advance(self,end,price_offset=0):
        while self.clock.t<end:
            t=self.clock.t
            if int(t)%60==0:self.base.metadata();self.drain()
            p=1.08+price_offset+.0001*math.sin(t/7)
            self.base.ws.frame(json.dumps(dict(action='candles',message={'assetId':142,'candles':[{'tf':0,'v':[p]}]})))
            self.drain(); self.feed.is_running=True; asyncio.run(self.feed._sampler_loop());self.drain()
    def fit(self,p=.7):
        model=self.bot.ensemble
        with patch.object(model._legacy.DualModelEnsemble,'_train',atomic.complete(p)):
            self.assertTrue(model.maybe_retrain(atomic.rows(450)))
    def train_logistic(self):
        for i in range(300):self.bot.jarvis.model.update([.1]*9,i%2)
    def execute(self):self.bot.is_running=True;asyncio.run(self.bot.execution_loop())
    def learn(self):self.bot.is_running=True;asyncio.run(self.bot.learning_loop())
    def receipts(self):return [(purpose,json.loads(raw)) for purpose,raw in self.j.db.execute('select purpose,evidence from forecasts order by purpose')]
    def test_actual_execution_and_candidate_settle(self):
        self.fit();self.advance(ANCHOR);self.execute();p,r=self.receipts()[0]
        self.assertEqual(p,'execution_ensemble');self.assertEqual(r['attribution']['generation']['generation_id'],self.bot.ensemble.generation.generation_id)
        self.assertEqual(r['candidate']['artifact'],ARTIFACT);self.assertEqual(len(r['window']['points']),20)
        self.assertEqual(r['window']['mode'],'300s');self.assertEqual(r['probability'],self.bot.last_ai_output['probability_up'])
        self.assertFalse(self.bot.last_ai_output['signal_candidate']);self.assertEqual(self.j.report()['pending'],1)
        self.advance(ANCHOR+303,price_offset=.0003);self.assertEqual(self.j.report()['outcomes'],{'resolved':1})
    def test_real_fitted_ensemble_integrated_execution(self):
        self.assertTrue(self.bot.ensemble.maybe_retrain(atomic.rows(550)))
        self.advance(ANCHOR);self.execute()
        r=dict(self.receipts())["execution_ensemble"]
        self.assertEqual(r["attribution"]["generation"]["sample_count"],550)
        self.assertAlmostEqual(r["probability"],self.bot.last_ai_output["probability_up"],places=6)
        self.assertEqual(r["candidate"]["artifact"],ARTIFACT)
    def test_actual_logistic_fallback_and_learning(self):
        self.bot.ensemble=None;self.train_logistic();self.advance(ANCHOR);self.execute();self.learn()
        rs=dict(self.receipts());self.assertEqual(set(rs),{'execution_logistic','tracker_logistic'})
        self.assertEqual(rs['execution_logistic']['attribution']['model_id'],rs['tracker_logistic']['attribution']['model_id'])
        self.assertEqual(rs['execution_logistic']['attribution']['state_sha256'],rs['tracker_logistic']['attribution']['state_sha256'])
        self.assertEqual(len(self.o.records),0)
    def test_actual_learning_ensemble_latest20(self):
        self.fit();self.train_logistic();self.bot.trackers.insert(0,self.ns['HorizonTracker']('30s',30,None,.00002));self.advance(ANCHOR);self.learn()
        r=dict(self.receipts())['learning_ensemble'];self.assertEqual(r['window']['mode'],'latest20');self.assertNotIn('candidate',r)
        self.assertEqual(len(self.bot._ens_pending),1)
    def test_navigation_void(self):
        self.fit();self.advance(ANCHOR);self.execute();self.feed.page.fire('framenavigated',self.feed.page.main_frame);self.drain()
        self.assertEqual(self.j.report()['pending'],0);self.assertEqual(self.j.report()['outcomes'],{'VOID:continuity_changed':1})
    def test_expiry_void(self):
        self.fit();self.advance(ANCHOR);self.execute();self.clock.t+=6;self.assertFalse(self.e.poll());self.assertEqual(self.j.report()['pending'],0)
    def test_duplicate_slot(self):
        self.fit();self.advance(ANCHOR);self.execute();self.execute();self.assertEqual(self.j.report()['forecasts'],1)
    def test_unobserved_history_rejected(self):
        self.fit();self.advance(ANCHOR);self.feed.history[0]=(self.feed.history[0][0],1.1)
        # Corrupt an in-window timestamp/price, not just an unused oldest row.
        t,p=self.feed.history[-100];self.feed.history[-100]=(t,p+.00001)
        self.execute();self.assertEqual(self.j.report()['forecasts'],0);self.assertEqual(self.j.report()['missed'],1)
    def test_disabled_parity(self):
        self.fit();self.advance(ANCHOR);self.bot._integrated_evidence=None;self.execute();self.assertEqual(self.j.report()['forecasts'],0);self.assertAlmostEqual(self.bot.last_ai_output['probability_up'],.7)
    def test_failed_journal_does_not_interrupt_prediction(self):
        self.fit();self.advance(ANCHOR)
        with patch.object(self.j,'commit',side_effect=OSError('fixture disk error')):self.execute()
        self.assertTrue(self.e.failed);self.assertAlmostEqual(self.bot.last_ai_output['probability_up'],.7)
    def test_retraining_after_prediction_retains_descriptor(self):
        self.fit();self.advance(ANCHOR);self.execute();r=self.receipts()[0][1]
        m=self.bot.ensemble
        with patch.object(m._legacy.DualModelEnsemble,'_train',atomic.complete(.2)):self.assertTrue(m.maybe_retrain(atomic.rows(700)))
        self.assertNotEqual(r['attribution']['generation']['generation_id'],m.generation.generation_id)
        self.assertEqual(self.receipts()[0][1],r)
    def test_pinned_source(self):
        p=Path(self.base.tmp.name)/'modified.py';p.write_text('pass')
        with self.assertRaises(ValueError):composed_source(p)

if __name__=='__main__':unittest.main()
