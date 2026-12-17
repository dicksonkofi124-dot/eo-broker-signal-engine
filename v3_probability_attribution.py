"""Offline ensemble inference attribution preview; not a live integration."""
import ast
import hashlib
import math
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from v3_broker_observation import BROKER_SHA256

MODE = 'OFFLINE_PROBABILITY_PREVIEW_ONLY'
MODEL_SOURCE_SHA256 = '8518acecea33f16b4dea85cabc636b43985ce57dccaf737aa431ea2553bfe69f'


def vector(values, minimum, maximum):
    if type(values) not in (list, tuple) or not minimum <= len(values) <= maximum:
        raise ValueError('vector length/type')
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise ValueError('nonfinite or unsupported input')
    return tuple(float(x) for x in values)


def digest(values):
    return hashlib.sha256(struct.pack('>I', len(values)) + struct.pack('>' + 'd'*len(values), *values)).hexdigest()


@dataclass(frozen=True)
class Receipt:
    prediction_id: str
    source: str
    epoch: str
    generation: int
    train_count: int
    started_at: float
    completed_at: float
    features: tuple
    feature_sha256: str
    price_vector_sha256: str | None
    entry: float
    horizon_seconds: int
    probability: float
    lgb_probability: float
    nn_probability: float
    direction: int
    confidence: str
    mode: str = MODE
    live_binding_allowed: bool = False
    durable: bool = False


class OfflineAttribution:
    """Bounded fixture collector. Short locks protect metadata, never model calls.

    No known generation before an observed successful training. Any failed/no-op
    retraining conservatively invalidates attribution. No model serialization or
    claim of artifact identity. Only one fixture model per collector.
    """
    def __init__(self, model, clock=time.time, monotonic=time.monotonic, capacity=4096):
        if type(capacity) is not int or not 1 <= capacity <= 4096:
            raise ValueError('capacity')
        self.model, self.clock, self.monotonic = model, clock, monotonic
        self.capacity, self.epoch = capacity, uuid.uuid4().hex
        self.lock = threading.Lock()
        self.revision = self.active = self.generation = 0
        self.snapshot = None
        self.failed = False
        self.records = []
        self.last_clock = None

    def _state(self, model):
        if model is not self.model or model.is_ready is not True:
            return None
        if type(model.train_count) is not int or model.train_count < 1:
            return None
        parts = (model.scaler, model.lgb_model, model.nn_model)
        if any(p is None for p in parts):
            return None
        return (model.train_count, *parts)

    @staticmethod
    def _same(a, b):
        return a is not None and b is not None and a[0] == b[0] and all(x is y for x,y in zip(a[1:], b[1:]))

    def _disable(self):
        with self.lock:
            self.failed = True
            self.snapshot = None
            self.revision += 1

    def _begin_train(self):
        with self.lock:
            self.revision += 1
            self.active += 1
            self.snapshot = None
            if self.active != 1:
                self.failed = True
            return self.revision

    def _end_train(self, model, token, result):
        with self.lock:
            self.active -= 1
            if self.failed or self.active or token != self.revision or result is not True:
                return
            state = self._state(model)
            if state is not None:
                self.generation += 1
                self.snapshot = state

    def train(self, model, samples):
        # Always call the original exactly once, even if attribution fails.
        token = None
        try:
            token = self._begin_train()
        except Exception:
            self._disable()
        result = None
        try:
            result = model.maybe_retrain(samples)
            return result
        finally:
            if token is not None:
                try:
                    self._end_train(model, token, result)
                except Exception:
                    self._disable()

    def _begin(self, model, features, source, prices, entry, horizon):
        with self.lock:
            if self.failed or self.active or not self._same(self.snapshot, self._state(model)):
                return None
            if source not in ('execution_ensemble', 'learning_ensemble'):
                raise ValueError('source')
            f = vector(features, 9, 9)
            p = vector(prices, 10, 20) if prices is not None else None
            if (source == 'execution_ensemble') != (p is not None):
                raise ValueError('price provenance')
            if type(entry) not in (float, int) or not math.isfinite(entry) or entry <= 0 or (p and (min(p) <= 0 or p[-1] != entry)):
                raise ValueError('entry')
            if type(horizon) is not int or horizon != 300:
                raise ValueError('horizon')
            wall, mono = self.clock(), self.monotonic()
            if not math.isfinite(wall) or not math.isfinite(mono) or wall <= 0:
                raise ValueError('clock')
            if self.last_clock is not None and wall < self.last_clock:
                raise ValueError('clock reversal')
            self.last_clock = wall
            return (self.revision, self.generation, self.snapshot, f, p, wall, mono)

    def _finish(self, model, features, source, prices, entry, horizon, token, pred):
        with self.lock:
            rev, generation, snapshot, f, p, wall, mono = token
            if self.failed or self.active or rev != self.revision or not self._same(snapshot, self._state(model)):
                return
            if f != vector(features,9,9) or (p is not None and p != vector(prices,10,20)):
                raise ValueError('input mutation')
            end, end_mono = self.clock(), self.monotonic()
            if not math.isfinite(end) or not math.isfinite(end_mono) or end < wall or end_mono < mono or end < self.last_clock or abs((end-wall)-(end_mono-mono)) > 0.25:
                raise ValueError('clock discontinuity')
            self.last_clock = end
            probs = vector([pred.proba, pred.lgb_proba, pred.nn_proba, pred.edge],4,4)
            if not all(0 <= x <= 1 for x in probs[:3]) or not math.isclose(probs[0]-.5, probs[3], abs_tol=1e-12):
                raise ValueError('invalid prediction')
            if type(pred.direction) is not int or pred.direction not in (-1,0,1) or pred.confidence not in ('Low','Medium','High'):
                raise ValueError('invalid prediction metadata')
            if len(self.records) >= self.capacity:
                raise ValueError('collector full')
            self.records.append(Receipt(uuid.uuid4().hex,source,self.epoch,generation,snapshot[0],wall,end,f,digest(f),digest(p) if p is not None else None,float(entry),horizon,*probs[:3],pred.direction,pred.confidence))

    def predict(self, model, features, source, prices, entry, horizon):
        token = None
        try:
            token = self._begin(model, features, source, prices, entry, horizon)
        except Exception:
            self._disable()
        # No extra model evaluation, alteration of result, or swallowed model error.
        pred = model.predict(features)
        if token is not None:
            try:
                self._finish(model, features, source, prices, entry, horizon, token, pred)
            except Exception:
                self._disable()
        return pred


METHODS = '''    def _offline_predict(self, features, source, prices, entry, horizon):
        observer = getattr(self, "_offline_probability_observer", None)
        if observer is None:
            return self.ensemble.predict(features)
        return observer.predict(self.ensemble, features, source, prices, entry, horizon)

    def _offline_retrain(self, samples):
        observer = getattr(self, "_offline_probability_observer", None)
        if observer is None:
            return self.ensemble.maybe_retrain(samples)
        return observer.train(self.ensemble, samples)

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
    once('    async def maybe_retrain_ensemble(self) -> None:', METHODS+'    async def maybe_retrain_ensemble(self) -> None:')
    once('await asyncio.to_thread(self.ensemble.maybe_retrain, samples)','await asyncio.to_thread(self._offline_retrain, samples)')
    once('        pred = self.ensemble.predict(features)\n        self._ens_pending.append', '        pred = self._offline_predict(features, "learning_ensemble", None, price, TRADE_EXPIRATION_SECONDS)\n        self._ens_pending.append')
    once('                        pred = self.ensemble.predict(features)\n','                        pred = self._offline_predict(features, "execution_ensemble", prices, prices[-1], TRADE_EXPIRATION_SECONDS)\n')
    compile(s,'<offline probability preview>','exec')
    return s


def fixture_class(path, fixture_globals):
    """Compile only selected broker methods in supplied offline fixture namespace."""
    s = preview_source(path)
    cls = next(n for n in ast.parse(s).body if isinstance(n, ast.ClassDef) and n.name == 'EOLivePredictorBot')
    names = {'_offline_predict','_offline_retrain','maybe_retrain_ensemble','_ens_add_sample','execution_loop'}
    ns, methods = dict(fixture_globals), {}
    for n in cls.body:
        if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names:
            exec(compile(ast.get_source_segment(s,n),'<offline probability method>','exec'),ns)
            methods[n.name] = ns[n.name]
    if set(methods) != names:
        raise ValueError('missing inference methods')
    return type('ProbabilityFixture',(),methods)
