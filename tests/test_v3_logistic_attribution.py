import ast
import asyncio
import copy
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from v3_logistic_attribution import (OfflineLogisticAttribution, state_digest,
    fixture_namespace, preview_source, observed_predict, MODE)
from v3_probability_attribution import digest

SOURCE = os.environ.get('EO_BROKER_AUDIT_SOURCE','')
F = [.1,.2,.3,.4,.5,.6,.7,.8,.9]
P = [1.08+i*.00001+ (i%3)*.000002 for i in range(20)]

class Tests(unittest.TestCase):
    def setUp(self):
        self.ns=fixture_namespace(SOURCE)
        self.m=self.ns['OnlineLogisticModel']()
        self.wall=1000.; self.mono=10.
        self.o=OfflineLogisticAttribution(self.m,'5m',lambda:self.wall,lambda:self.mono)
        self.m._offline_logistic_observer=self.o
    def predict(self, features=None, source='execution_logistic', prices=P, entry=P[-1], horizon=300):
        return observed_predict(self.m,F.copy() if features is None else features,source,prices,entry,horizon)
    def test_actual_model_parity(self):
        plain=fixture_namespace(SOURCE,preview=False)['OnlineLogisticModel']()
        for i in range(45):
            f=[x*(i+1)/30 for x in F]
            self.m.update(f,i%2); plain.update(f,i%2)
        self.assertEqual(self.m.to_dict(),plain.to_dict())
        self.assertEqual(self.predict(),plain.predict_proba(F))
        r,=self.o.records
        self.assertEqual(r.probability,plain.predict_proba(F))
        self.assertEqual((r.generation,r.n_updates),(45,45))
        self.assertEqual(r.state_sha256,state_digest(plain))
    def test_initial_unverified(self):
        self.predict(); r,=self.o.records
        self.assertEqual(r.state_origin,'initial_unverified'); self.assertFalse(r.durable or r.live_binding_allowed); self.assertEqual(r.mode,MODE)
    def test_fingerprints(self):
        self.predict(); r,=self.o.records
        self.assertEqual(r.features,tuple(F)); self.assertEqual(r.feature_sha256,digest(F)); self.assertEqual(r.price_vector_sha256,digest(P))
    def test_update_generation(self):
        self.predict(); self.m.update(F,1); self.predict(); a,b=self.o.records
        self.assertNotEqual(a.state_sha256,b.state_sha256); self.assertEqual((a.generation,b.generation),(0,1)); self.assertNotEqual(a.prediction_id,b.prediction_id)
    def test_restore_same_count_different_state(self):
        self.predict(); d=copy.deepcopy(self.m.to_dict()); d['b']=.4
        self.m.load_dict(d); self.predict(); a,b=self.o.records
        self.assertEqual(a.n_updates,b.n_updates); self.assertNotEqual(a.state_sha256,b.state_sha256); self.assertEqual(b.state_origin,'restored_unverified')
    def test_restore_equal_state_new_generation(self):
        self.predict(); self.m.load_dict(copy.deepcopy(self.m.to_dict())); self.predict(); a,b=self.o.records
        self.assertEqual(a.state_sha256,b.state_sha256); self.assertNotEqual(a.generation,b.generation)
    def test_normalizer_fingerprint(self):
        a=state_digest(self.m); self.m.stats.mean[0]=.1; self.assertNotEqual(a,state_digest(self.m))
    def test_weight_fingerprint(self):
        a=state_digest(self.m); self.m.w[0]=.1; self.assertNotEqual(a,state_digest(self.m))
    def test_untracked_mutation(self):
        self.m.b=.5; p=self.predict(); self.assertEqual(p,self.m.predict_proba(F)); self.assertTrue(self.o.failed); self.assertFalse(self.o.records)
    def test_untracked_before_update(self):
        self.m.b=.5; self.m.update(F,1); self.predict(); self.assertTrue(self.o.failed); self.assertFalse(self.o.records)
    def test_failed_partial_load(self):
        d=copy.deepcopy(self.m.to_dict()); d['b']=.3; d['n_updates']='bad'
        with self.assertRaises(ValueError):self.m.load_dict(d)
        self.assertEqual(self.m.b,.3); self.predict(); self.assertTrue(self.o.failed); self.assertFalse(self.o.records)
    def test_failed_update(self):
        with self.assertRaises(TypeError): self.m.update(F,'bad')
        self.predict(); self.assertTrue(self.o.failed); self.assertFalse(self.o.records)
    def test_update_during_prediction(self):
        original=self.m.predict_proba
        def f(x): self.m.update(F,1); return original(x)
        self.m.predict_proba=f; self.predict(); self.assertFalse(self.o.records); self.m.predict_proba=original; self.predict(); self.assertEqual(len(self.o.records),1)
    def test_prediction_during_update(self):
        entered=threading.Event(); release=threading.Event(); original=self.m._offline_original_update
        def update(*args):
            entered.set()
            if not release.wait(5): raise RuntimeError('fixture timeout')
            return original(*args)
        self.m._offline_original_update=update
        worker=threading.Thread(target=self.m.update,args=(F,1)); worker.start()
        try:
            self.assertTrue(entered.wait(5)); self.predict(); self.assertFalse(self.o.records)
        finally:
            release.set(); worker.join(5)
        self.assertFalse(worker.is_alive()); self.predict(); self.assertEqual(len(self.o.records),1)
    def test_clock_reversal(self):
        self.predict(); self.wall-=1; self.predict(); self.assertTrue(self.o.failed); self.assertEqual(len(self.o.records),1)
    def test_clock_discontinuity(self):
        original=self.m.predict_proba
        def f(x):self.wall+=1;return original(x)
        self.m.predict_proba=f;self.predict();self.assertTrue(self.o.failed);self.assertFalse(self.o.records)
    def test_bad_features(self):
        self.predict(features=[True]*9);self.assertTrue(self.o.failed);self.assertFalse(self.o.records)
    def test_feature_mutation(self):
        original=self.m.predict_proba
        def f(x):x[0]=.7;return original(x)
        self.m.predict_proba=f;self.predict();self.assertTrue(self.o.failed)
    def test_bad_horizon(self):
        self.predict(horizon=30);self.assertTrue(self.o.failed);self.assertFalse(self.o.records)
    def test_bad_entry(self):
        self.predict(entry=2.);self.assertTrue(self.o.failed)
    def test_tracker_feature_only(self):
        self.predict(source='tracker_logistic',prices=None);r,=self.o.records;self.assertIsNone(r.price_vector_sha256)
    def test_bad_probability(self):
        self.m.predict_proba=lambda _:1.1;self.assertEqual(self.predict(),1.1);self.assertTrue(self.o.failed)
    def test_prediction_exception(self):
        def fail(_):raise RuntimeError('fixture prediction')
        self.m.predict_proba=fail
        with self.assertRaisesRegex(RuntimeError,'fixture prediction'):self.predict()
        self.assertFalse(self.o.records)
    def test_capacity(self):
        self.o.capacity=1;self.predict();self.predict();self.assertTrue(self.o.failed);self.assertEqual(len(self.o.records),1)
    def test_wrong_model(self):
        m=self.ns['OnlineLogisticModel']();self.o.predict(m,F,'execution_logistic',P,P[-1],300);self.assertTrue(self.o.failed);self.assertFalse(self.o.records)
    def test_invalid_state(self):
        self.m.stats.var[0]=-1
        with self.assertRaises(ValueError):state_digest(self.m)

class SourceTests(unittest.TestCase):
    def setUp(self):
        self.bot=None
        async def sleep(_):self.bot.is_running=False
        def forbidden(*a,**k):raise AssertionError('unexpected publishing')
        self.ns=fixture_namespace(SOURCE,dict(EDGE_MODE='fixed',ALLOWED_UTC_HOURS=[],SIGNAL_GATE='strict',BREAKEVEN=1/1.85,SEQUENCE_LENGTH=20,SIGNAL_TEST_MODE=False,TEST_INTERVAL_SECONDS=60,logger=logging.getLogger('offline-logistic'),time=time,asyncio=SimpleNamespace(sleep=sleep),broadcast_telegram=forbidden,format_signal=forbidden))
        self.j=self.ns['JarvisLearningModule'](); self.t=self.ns['HorizonTracker']('5m',300,300,.00005);self.t.model=self.j.model
        self.o=OfflineLogisticAttribution(self.j.model,'5m'); self.j.model._offline_logistic_observer=self.o
        self.bot=SimpleNamespace(jarvis=self.j,ensemble=None,is_running=True,trading_unlocked=True,last_signal_time=datetime.now()-timedelta(hours=1),last_ai_status_log_at=time.monotonic(),feed=SimpleNamespace(has_fresh_price=lambda:True,has_full_price_window=lambda:True,get_window=lambda _:P.copy(),get_latest_prices=lambda _:P.copy()))
    def train(self,n):
        for i in range(n):self.j.model.update(F,i%2)
    def test_warmup_actual_execution(self):
        asyncio.run(self.ns['execution_loop'](self.bot));r,=self.o.records
        self.assertEqual(r.source,'warmup_logistic');self.assertEqual(self.bot.last_ai_output['probability_up'],round(r.probability,6));self.assertFalse(self.bot.last_ai_output['signal_candidate'])
    def test_ready_actual_execution(self):
        self.train(300);asyncio.run(self.ns['execution_loop'](self.bot));r,=self.o.records
        self.assertEqual(r.source,'execution_logistic');self.assertEqual(self.bot.last_ai_output['probability_up'],round(r.probability,6));self.assertFalse(self.bot.last_ai_output['signal_candidate'])
    def test_shared_model_tracker_and_jarvis(self):
        self.train(300);self.t.add_sample(datetime.now(timezone.utc),F,P[-1]);self.j.evaluate_sequence(P);a,b=self.o.records
        self.assertEqual((a.model_id,a.state_sha256),(b.model_id,b.state_sha256));self.assertEqual((a.source,b.source),('tracker_logistic','execution_logistic'))
    def test_tracker_warmup_no_prediction(self):
        self.t.add_sample(datetime.now(timezone.utc),F,P[-1]);self.assertFalse(self.o.records);self.assertIsNone(self.t.pending[0][-1])
    def test_actual_tracker_resolution_update(self):
        self.train(30);now=datetime.now(timezone.utc);self.t.add_sample(now,F,P[-1]);self.t.resolve(now+timedelta(seconds=300),P[-1]+.001);self.assertEqual(self.o.generation,31);self.assertEqual(self.j.model.n_updates,31)
    def test_other_horizon(self):
        t=self.ns['HorizonTracker']('30s',30,None,.00002);o=OfflineLogisticAttribution(t.model,'30s');t.model._offline_logistic_observer=o
        for i in range(30):t.model.update(F,i%2)
        t.add_sample(datetime.now(timezone.utc),F,P[-1]);r,=o.records;self.assertEqual(r.horizon_seconds,30);self.assertNotEqual(r.model_id,self.o.model_id)
    def test_disabled_parity(self):
        self.j.model._offline_logistic_observer=None;self.train(300);self.j.evaluate_sequence(P);self.assertFalse(self.o.records)
    def test_source_guard(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'broker.py';p.write_text('pass')
            with self.assertRaisesRegex(ValueError,'checksum'):preview_source(p)
    def test_protected_ast(self):
        a,b=(ast.parse(s) for s in (Path(SOURCE).read_text(),preview_source(SOURCE)))
        def methods(t):return {(c.name,m.name):ast.dump(m) for c in t.body if isinstance(c,ast.ClassDef) for m in c.body if isinstance(m,(ast.FunctionDef,ast.AsyncFunctionDef))}
        aa,bb=methods(a),methods(b)
        changed={k for k in aa if aa[k]!=bb[k]}
        self.assertEqual(changed,{('OnlineLogisticModel','update'),('OnlineLogisticModel','load_dict'),('JarvisLearningModule','evaluate_sequence'),('HorizonTracker','add_sample'),('EOLivePredictorBot','execution_loop')})
        for name in ('update','load_dict'):
            self.assertEqual(aa['OnlineLogisticModel',name].replace("name='"+name+"'","name='_offline_original_"+name+"'",1),bb['OnlineLogisticModel','_offline_original_'+name])

if __name__=='__main__':unittest.main()
