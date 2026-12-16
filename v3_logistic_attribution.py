"""Source-pinned offline online-logistic attribution; no runtime activation."""
from __future__ import annotations
import ast
import hashlib
import math
import struct
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from v3_broker_observation import BROKER_SHA256
from v3_probability_attribution import vector, digest

MODE = 'OFFLINE_LOGISTIC_PREVIEW_ONLY'
HORIZONS = {'30s':30, '1m':60, '5m':300, '15m':900, '1h':3600}


def state_digest(model):
    """Hash actual numeric inference state, not merely the update count."""
    n, sn = model.n_updates, model.stats.n
    if any(type(x) is not int or not 0 <= x < 2**64 for x in (n,sn)):
        raise ValueError('invalid counters')
    w, mean, var = (vector(x,9,9) for x in (model.w,model.stats.mean,model.stats.var))
    b,l2 = vector([model.b,model.l2],2,2)
    if min(var) < 0 or l2 < 0:
        raise ValueError('invalid state')
    payload = struct.pack('>QQ',n,sn) + struct.pack('>29d',*(w+mean+var+(b,l2)))
    return hashlib.sha256(b'EO-LOGISTIC-STATE-V1\0'+bytes.fromhex(BROKER_SHA256)+payload).hexdigest()


@dataclass(frozen=True)
class LogisticReceipt:
    prediction_id: str
    epoch: str
    model_id: str
    model_name: str
    generation: int
    state_sha256: str
    state_origin: str
    n_updates: int
    source: str
    started_at: float
    completed_at: float
    features: tuple
    feature_sha256: str
    price_vector_sha256: str | None
    entry: float
    horizon_seconds: int
    probability: float
    mode: str = MODE
    live_binding_allowed: bool = False
    durable: bool = False


class OfflineLogisticAttribution:
    """One model per collector; a shared Jarvis/5m tracker uses one collector.

    Initial and restored state provenance is not independently authenticated.
    Reject overlap, failed mutations, unexpected state and inconsistent clocks.
    Only fixture models are attached; no environment activation is provided.
    """
    def __init__(self, model, model_name, clock=time.time, monotonic=time.monotonic, capacity=4096):
        if model_name not in HORIZONS or type(capacity) is not int or not 1 <= capacity <= 4096:
            raise ValueError('collector configuration')
        self.model, self.model_name = model, model_name
        self.clock, self.monotonic, self.capacity = clock, monotonic, capacity
        self.epoch, self.model_id = uuid.uuid4().hex, uuid.uuid4().hex
        self.lock = threading.Lock()
        self.revision = self.active = self.generation = 0
        self.failed = False
        self.snapshot = state_digest(model)
        self.origin = 'initial_unverified'
        self.records = []
        self.last_clock = None

    def _disable(self):
        with self.lock:
            self.failed = True
            self.snapshot = None
            self.revision += 1

    def mutate(self, model, operation, fn, *args):
        token = None
        try:
            with self.lock:
                if model is not self.model or operation not in ('update','load'):
                    raise ValueError('wrong mutation')
                if not self.active and self.snapshot is not None and state_digest(model) != self.snapshot:
                    self.failed = True
                self.revision += 1
                self.active += 1
                token = self.revision
                self.snapshot = None
                if self.active != 1:
                    self.failed = True
        except Exception:
            self._disable()
        ok = False
        try:
            result = fn(*args)
            ok = True
            return result
        finally:
            if token is not None:
                try:
                    with self.lock:
                        self.active -= 1
                        if not ok:
                            self.failed = True
                        if not self.failed and not self.active and token == self.revision:
                            self.snapshot = state_digest(model)
                            self.generation += 1
                            self.origin = 'restored_unverified' if operation == 'load' else 'observed_update_unverified_lineage'
                except Exception:
                    self._disable()

    def _begin(self, model, features, source, prices, entry, horizon):
        with self.lock:
            if self.failed or self.active:
                return None
            if model is not self.model or self.snapshot != state_digest(model):
                raise ValueError('untracked model change')
            if type(horizon) is not int or horizon != HORIZONS[self.model_name]:
                raise ValueError('horizon mismatch')
            if source not in ('execution_logistic','warmup_logistic','tracker_logistic'):
                raise ValueError('source')
            if source != 'tracker_logistic' and self.model_name != '5m':
                raise ValueError('execution model mismatch')
            f = vector(features,9,9)
            p = vector(prices,10,20) if prices is not None else None
            if (source == 'tracker_logistic') != (p is None):
                raise ValueError('price provenance')
            entry, = vector([entry],1,1)
            if entry <= 0 or (p is not None and (min(p) <= 0 or p[-1] != entry)):
                raise ValueError('entry')
            wall, mono = self.clock(), self.monotonic()
            if not math.isfinite(wall) or not math.isfinite(mono) or wall <= 0 or (self.last_clock is not None and wall < self.last_clock):
                raise ValueError('clock')
            self.last_clock = wall
            return (self.revision,self.generation,self.snapshot,self.origin,model.n_updates,f,p,wall,mono,entry)

    def _finish(self, model, features, source, prices, horizon, token, probability):
        with self.lock:
            rev,gen,sha,origin,n,f,p,wall,mono,entry = token
            if self.failed or self.active or rev != self.revision:
                return
            if sha != state_digest(model) or sha != self.snapshot:
                raise ValueError('state changed during prediction')
            if f != vector(features,9,9) or (p is not None and p != vector(prices,10,20)):
                raise ValueError('input changed')
            prob, = vector([probability],1,1)
            end,end_mono = self.clock(),self.monotonic()
            if not 0 <= prob <= 1 or not math.isfinite(end) or not math.isfinite(end_mono) or end < wall or end < self.last_clock or end_mono < mono or abs((end-wall)-(end_mono-mono)) > .25:
                raise ValueError('probability or clock')
            if len(self.records) >= self.capacity:
                raise ValueError('collector full')
            self.last_clock = end
            self.records.append(LogisticReceipt(uuid.uuid4().hex,self.epoch,self.model_id,self.model_name,gen,sha,origin,n,source,wall,end,f,digest(f),digest(p) if p is not None else None,entry,horizon,prob))

    def predict(self, model, features, source, prices, entry, horizon):
        token = None
        try:
            token = self._begin(model,features,source,prices,entry,horizon)
        except Exception:
            self._disable()
        probability = model.predict_proba(features)
        if token is not None:
            try:
                self._finish(model,features,source,prices,horizon,token,probability)
            except Exception:
                self._disable()
        return probability


def observed_predict(model, features, source, prices, entry, horizon):
    observer = getattr(model,'_offline_logistic_observer',None)
    if observer is None:
        return model.predict_proba(features)
    return observer.predict(model,features,source,prices,entry,horizon)


WRAPPERS = '''    def update(self, features, label):
        observer = getattr(self, "_offline_logistic_observer", None)
        if observer is None:
            return self._offline_original_update(features, label)
        return observer.mutate(self, "update", self._offline_original_update, features, label)

    def load_dict(self, d):
        observer = getattr(self, "_offline_logistic_observer", None)
        if observer is None:
            return self._offline_original_load_dict(d)
        return observer.mutate(self, "load", self._offline_original_load_dict, d)

'''


def preview_source(path):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != BROKER_SHA256:
        raise ValueError('production source checksum mismatch')
    s = raw.decode('utf-8')
    def once(old,new):
        nonlocal s
        if s.count(old) != 1:
            raise ValueError('unexpected source anchor')
        s = s.replace(old,new,1)
    once('    def update(self, features: list[float], label: float) -> None:', WRAPPERS+'    def _offline_original_update(self, features: list[float], label: float) -> None:')
    once('    def load_dict(self, d: dict) -> None:', '    def _offline_original_load_dict(self, d: dict) -> None:')
    once('edge = self.model.predict_proba(features) - 0.5', 'edge = _offline_logistic_predict(self.model, features, "execution_logistic", prices, prices[-1], TRADE_EXPIRATION_SECONDS) - 0.5')
    once('edge = (self.model.predict_proba(features) - 0.5)', 'edge = (_offline_logistic_predict(self.model, features, "tracker_logistic", None, price, self.seconds) - 0.5)')
    once('probability = self.jarvis.model.predict_proba(features)', 'probability = _offline_logistic_predict(self.jarvis.model, features, "warmup_logistic", prices, prices[-1], TRADE_EXPIRATION_SECONDS)')
    compile(s,'<offline logistic preview>','exec')
    return s


def fixture_namespace(path, overrides=None, *, preview=True):
    """Compile actual pure-Python model classes and selected broker methods only.

    Constants below are extracted as literal assignments from the pinned source;
    environment, imports, browser, database and full bot constructor never run.
    """
    s = preview_source(path)
    if not preview:
        s = Path(path).read_text()
    tree = ast.parse(s)
    ns = dict(math=math,deque=deque,datetime=datetime,timezone=timezone,Optional=Optional,
              _offline_logistic_predict=observed_predict)
    constants = {'FEATURE_NAMES','N_FEATURES','LR_START','LR_FLOOR','LR_DECAY_SAMPLES','L2_STRENGTH','GRAD_CLIP','STATS_MIN_ALPHA','HORIZONS','MIN_TRAIN_SAMPLES','TRADE_EXPIRATION_SECONDS','MIN_EDGE','MEDIUM_EDGE','HIGH_EDGE','STORE_EVERY_N','SIGNAL_COOLDOWN_SECONDS'}
    for n in tree.body:
        if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name) and n.targets[0].id in constants:
            name = n.targets[0].id
            ns[name] = len(ns['FEATURE_NAMES']) if name=='N_FEATURES' else ast.literal_eval(n.value)
    if overrides:
        ns.update(overrides)
    classes = {'RunningStats','OnlineLogisticModel','JarvisLearningModule','HorizonTracker'}
    for n in tree.body:
        if (isinstance(n,ast.ClassDef) and n.name in classes) or (isinstance(n,ast.FunctionDef) and n.name=='extract_features'):
            exec(compile(ast.get_source_segment(s,n),'<offline logistic fixture>','exec'),ns)
        if isinstance(n,ast.ClassDef) and n.name=='EOLivePredictorBot':
            method = next(m for m in n.body if isinstance(m,ast.AsyncFunctionDef) and m.name=='execution_loop')
            exec(compile(ast.get_source_segment(s,method),'<offline execution fixture>','exec'),ns)
    return ns
