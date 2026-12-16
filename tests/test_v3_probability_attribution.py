import ast
import asyncio
from datetime import datetime, timezone, timedelta
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from v3_probability_attribution import OfflineAttribution, preview_source, fixture_class, digest

FEATURES = [0.1] * 9
PRICES = [1.08+i*.00001 for i in range(20)]
SOURCE = os.environ.get('EO_BROKER_AUDIT_SOURCE', '')

class Model:
    def __init__(self):
        self.is_ready = True
        self.train_count = 1
        self.scaler, self.lgb_model, self.nn_model = object(), object(), object()
        self.calls = self.trains = 0
        self.result = SimpleNamespace(proba=.56, edge=.06, lgb_proba=.55, nn_proba=.575, direction=1, confidence='High')
        self.train_action = None
        self.predict_action = None
    def maybe_retrain(self, samples):
        self.trains += 1
        if self.train_action:
            return self.train_action()
        self.train_count += 1
        self.scaler, self.lgb_model, self.nn_model = object(), object(), object()
        return True
    def predict(self, features):
        self.calls += 1
        if self.predict_action:
            self.predict_action(features)
        return self.result

class AttributionTests(unittest.TestCase):
    def setUp(self):
        self.model = Model()
        self.wall = 1000.0
        self.mono = 100.0
        self.obs = OfflineAttribution(self.model, lambda:self.wall, lambda:self.mono)
    def train(self):
        return self.obs.train(self.model, [])
    def predict(self, features=None, prices=PRICES, source='execution_ensemble', entry=PRICES[-1], horizon=300):
        return self.obs.predict(self.model, FEATURES.copy() if features is None else features, source, prices, entry,horizon)
    def test_unknown_initial_generation(self):
        self.assertIs(self.predict(), self.model.result)
        self.assertEqual(self.obs.records, [])
    def test_success_and_exact_return(self):
        self.assertTrue(self.train())
        self.assertIs(self.predict(), self.model.result)
        r, = self.obs.records
        self.assertEqual((r.generation,r.train_count,r.probability,r.direction), (1,2,.56,1))
        self.assertEqual(r.feature_sha256,digest(FEATURES))
        self.assertEqual(r.price_vector_sha256,digest(PRICES))
        self.assertFalse(r.live_binding_allowed or r.durable)
        self.assertEqual(self.model.calls,1)
    def test_learning_feature_only(self):
        self.train(); self.predict(prices=None, source='learning_ensemble')
        self.assertIsNone(self.obs.records[0].price_vector_sha256)
    def test_distinct_ids(self):
        self.train(); self.predict(); self.predict()
        self.assertNotEqual(self.obs.records[0].prediction_id,self.obs.records[1].prediction_id)
    def test_generation_changes(self):
        self.train(); self.predict(); self.train(); self.predict()
        self.assertEqual([r.generation for r in self.obs.records],[1,2])
    def test_noop_revokes(self):
        self.train(); self.model.train_action=lambda:False; self.assertFalse(self.train()); self.predict()
        self.assertEqual(self.obs.records,[])
    def test_partial_failure_revokes(self):
        self.train()
        def fail():
            self.model.scaler=object(); return False
        self.model.train_action=fail; self.train(); self.predict(); self.assertEqual(self.obs.records,[])
    def test_exception_preserved(self):
        self.train()
        def fail(): raise RuntimeError('fixture training error')
        self.model.train_action=fail
        with self.assertRaisesRegex(RuntimeError,'fixture training error'): self.train()
        self.predict(); self.assertEqual(self.obs.records,[])
    def test_retrain_during_predict(self):
        self.train(); self.model.predict_action=lambda _: self.train(); self.predict()
        self.assertEqual(self.obs.records,[]); self.assertEqual(self.model.calls,1)
    def test_predict_during_worker_retrain(self):
        self.train(); entered, release = threading.Event(), threading.Event()
        def train():
            entered.set(); release.wait(5); self.model.train_count+=1; return True
        self.model.train_action=train
        worker=threading.Thread(target=self.train); worker.start()
        try:
            self.assertTrue(entered.wait(5)); self.predict(); self.assertEqual(self.obs.records,[])
        finally:
            release.set(); worker.join(5)
        self.assertFalse(worker.is_alive()); self.predict(); self.assertEqual(len(self.obs.records),1)
    def test_component_replacement(self):
        self.train(); self.model.scaler=object(); self.predict(); self.assertEqual(self.obs.records,[])
    def test_component_replacement_during_predict(self):
        self.train(); self.model.predict_action=lambda _:setattr(self.model,'nn_model',object()); self.predict(); self.assertEqual(self.obs.records,[])
    def test_missing_component(self):
        self.model.train_action=lambda:True; self.model.nn_model=None; self.train(); self.predict(); self.assertEqual(self.obs.records,[])
    def test_bad_features(self):
        self.train(); self.predict(features=[float('nan')]*9); self.assertTrue(self.obs.failed); self.assertEqual(self.model.calls,1)
    def test_boolean_features(self):
        self.train(); self.predict(features=[True]*9); self.assertTrue(self.obs.failed)
    def test_input_mutation(self):
        self.train(); self.model.predict_action=lambda f:f.__setitem__(0,.2); self.predict(); self.assertTrue(self.obs.failed)
    def test_invalid_entry(self):
        self.train(); self.predict(entry=2.0); self.assertTrue(self.obs.failed)
    def test_wrong_horizon(self):
        self.train(); self.predict(horizon=180); self.assertTrue(self.obs.failed)
    def test_inconsistent_probability(self):
        self.train(); self.model.result.edge=.3; self.predict(); self.assertTrue(self.obs.failed)
    def test_missing_probability(self):
        self.train(); self.model.result.nn_proba=None; self.predict(); self.assertTrue(self.obs.failed)
    def test_clock_reversal(self):
        self.train(); self.model.predict_action=lambda _:setattr(self,'wall',999); self.predict(); self.assertTrue(self.obs.failed)
    def test_clock_discontinuity(self):
        self.train(); self.model.predict_action=lambda _:setattr(self,'wall',1002); self.predict(); self.assertTrue(self.obs.failed)
    def test_capacity(self):
        self.obs.capacity=1; self.train(); self.predict(); self.predict(); self.assertTrue(self.obs.failed); self.assertEqual(len(self.obs.records),1); self.assertEqual(self.model.calls,2)
    def test_predict_exception_preserved(self):
        self.train()
        def fail(_): raise RuntimeError('fixture predict error')
        self.model.predict_action=fail
        with self.assertRaisesRegex(RuntimeError,'fixture predict error'):self.predict()
        self.assertEqual(self.obs.records,[])

class SourceTests(unittest.TestCase):
    def setUp(self):
        self.model=Model(); self.obs=OfflineAttribution(self.model)
        self.obs.train(self.model,[])
        self.sleeps=0
        self.bot=None
        async def sleep(_):
            self.sleeps+=1; self.bot.is_running=False
        async def to_thread(fn,*args): return await asyncio.to_thread(fn,*args)
        async def db(fn): return fn()
        def forbidden(*a,**k): raise AssertionError('unexpected publish')
        globals_={'datetime':datetime,'timezone':timezone,'time':time,'asyncio':SimpleNamespace(sleep=sleep,to_thread=to_thread),'db':db,'logger':logging.getLogger('offline-fixture'),'TRADE_EXPIRATION_SECONDS':300,'SIGNAL_COOLDOWN_SECONDS':300,'SEQUENCE_LENGTH':20,'MIN_TRAIN_SAMPLES':400,'SIGNAL_TEST_MODE':False,'TEST_INTERVAL_SECONDS':60,'ENSEMBLE_CHECK_SECONDS':0,'broadcast_telegram':forbidden,'format_signal':forbidden}
        cls=fixture_class(SOURCE,globals_); self.bot=cls(); b=self.bot
        b.ensemble=self.model; b._offline_probability_observer=self.obs
        b._ens_pending=[]; b._ens_gate_allows=lambda:False; b._ens_gate_status=lambda:'blocked'
        b.is_running=True; b.trading_unlocked=True; b.last_signal_time=datetime.now()-timedelta(hours=1); b.last_ai_status_log_at=time.monotonic()
        b.feed=SimpleNamespace(has_fresh_price=lambda:True,has_full_price_window=lambda:True,get_window=lambda _:PRICES.copy(),get_latest_prices=lambda _:PRICES.copy())
        b.jarvis=SimpleNamespace(extract_features=lambda _:FEATURES.copy(),gate_status=lambda:'blocked',model=SimpleNamespace(n_updates=500))
        b._ens_checked_at=0; b.load_samples_for_ensemble=lambda:[{}]*500
    def test_real_learning_callsite(self):
        now=datetime.now(timezone.utc); self.bot._ens_add_sample(now,FEATURES.copy(),PRICES[-1]); r,=self.obs.records
        self.assertEqual(r.source,'learning_ensemble'); self.assertIs(self.bot._ens_pending[0][2],self.model.result)
    def test_real_execution_callsite(self):
        asyncio.run(self.bot.execution_loop()); r,=self.obs.records
        self.assertEqual(r.source,'execution_ensemble'); self.assertEqual(self.bot.last_ai_output['probability_up'],.56); self.assertFalse(self.bot.last_ai_output['signal_candidate'])
    def test_before_filter_await(self):
        self.bot._ens_gate_allows=lambda:True
        async def filters(*args):
            self.assertEqual(len(self.obs.records),1); await asyncio.sleep(0); return 0,'fixture blocked'
        self.bot._check_filters=filters
        asyncio.run(self.bot.execution_loop()); self.assertEqual(self.bot.last_ai_output['reason'],'fixture blocked')
    def test_disabled_execution_parity(self):
        self.bot._offline_probability_observer=None; asyncio.run(self.bot.execution_loop()); self.assertEqual(self.model.calls,1); self.assertEqual(self.obs.records,[]); self.assertEqual(self.bot.last_ai_output['probability_up'],.56)
    def test_real_retraining_callsite(self):
        asyncio.run(self.bot.maybe_retrain_ensemble()); self.assertEqual(self.obs.generation,2); self.assertEqual(self.model.trains,2)
    def test_source_guard(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'broker.py'; p.write_text('pass')
            with self.assertRaisesRegex(ValueError,'checksum'):preview_source(p)
    def test_protected_ast(self):
        original=ast.parse(Path(SOURCE).read_text()); preview=ast.parse(preview_source(SOURCE))
        def methods(tree):
            return {(c.name,n.name):ast.dump(n) for c in tree.body if isinstance(c,ast.ClassDef) for n in c.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
        a,b=methods(original),methods(preview)
        changed={k for k in a if a[k]!=b[k]}
        self.assertEqual(changed,{('EOLivePredictorBot',x) for x in ('maybe_retrain_ensemble','_ens_add_sample','execution_loop')})

if __name__=='__main__':unittest.main()
