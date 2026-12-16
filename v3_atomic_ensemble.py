"""Stage 4C: isolated, source-pinned atomic publication experiment.

Not a broker patch or live model activation. Only explicitly supplied audited
source is executed, and no production models are imported or restored.
"""
from __future__ import annotations

import hashlib
import math
import struct
import sys
import threading
import time
import types
import uuid
from dataclasses import dataclass
from pathlib import Path

SOURCE_SHA256 = "8518acecea33f16b4dea85cabc636b43985ce57dccaf737aa431ea2553bfe69f"
N_FEATURES = 9
MIN_SAMPLES = 450
MAX_SAMPLES = 10_000  # experimental bounded input; not a new production limit


def load_audited_source(path):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("Audited ensemble source checksum mismatch")
    name = "_eo_stage4c_" + uuid.uuid4().hex
    module = types.ModuleType(name)
    # dataclasses may resolve annotations via sys.modules during definition.
    sys.modules[name] = module
    try:
        exec(compile(raw, "<audited-ensemble>", "exec"), module.__dict__)
    finally:
        sys.modules.pop(name, None)
    return module


def _number(x):
    if type(x) not in (int, float) or not math.isfinite(x):
        raise ValueError("Expected finite real number")
    return float(x)


def _copy_samples(samples):
    if type(samples) is not list or not MIN_SAMPLES <= len(samples) <= MAX_SAMPLES:
        raise ValueError("Invalid sample count")
    rows = []
    h = hashlib.sha256(b"eo-stage4c-training-v1\0" + bytes.fromhex(SOURCE_SHA256))
    h.update(struct.pack(">Q", len(samples)))
    for row in samples:
        if type(row) is not dict or type(row.get("features")) not in (list, tuple):
            raise ValueError("Invalid sample")
        f = [_number(x) for x in row["features"]]
        y = row.get("label")
        if len(f) != N_FEATURES or type(y) is not int or y not in (0, 1):
            raise ValueError("Invalid feature count or label")
        h.update(struct.pack(">9dB", *f, y))
        rows.append({"features": f, "label": y})
    # This does not authenticate where or when the supplied rows were obtained.
    return rows, h.hexdigest()


@dataclass(frozen=True)
class Generation:
    epoch: str
    number: int
    generation_id: str
    source_sha256: str
    training_input_sha256: str
    sample_count: int
    published_at: float


@dataclass(frozen=True)
class AttributedPrediction:
    prediction: object  # original audited EnsemblePrediction object
    generation: Generation | None


@dataclass(frozen=True)
class _Snapshot:
    generation: Generation
    model: object
    inference_lock: object


def _validate_candidate(candidate, rows):
    import numpy as np
    lgb, nn, scaler = candidate.lgb_model, candidate.nn_model, candidate.scaler
    if lgb is None or nn is None or scaler is None:
        raise ValueError("Incomplete candidate")
    for component in (lgb, nn, scaler):
        if component.n_features_in_ != N_FEATURES:
            raise ValueError("Feature schema mismatch")
    for component in (lgb, nn):
        if not np.array_equal(component.classes_, [0, 1]):
            raise ValueError("Class order mismatch")
    for name in ("mean_", "var_", "scale_"):
        values = np.asarray(getattr(scaler, name))
        if values.shape != (N_FEATURES,) or not np.all(np.isfinite(values)):
            raise ValueError("Invalid scaler")
        if name == "scale_" and np.any(values <= 0):
            raise ValueError("Invalid scaler scale")
        if name == "var_" and np.any(values < 0):
            raise ValueError("Invalid scaler variance")
    # Smoke probes, not validation-set evidence or a profitability criterion.
    probes = np.array([[0.] * N_FEATURES] + [rows[i]["features"]
                       for i in (0, len(rows)//2, len(rows)-1)])
    scaled = np.asarray(scaler.transform(probes))
    if scaled.shape != probes.shape or not np.all(np.isfinite(scaled)):
        raise ValueError("Invalid transformed features")
    for probabilities in (lgb.predict_proba(probes), nn.predict_proba(scaled)):
        p = np.asarray(probabilities)
        if (p.shape != (len(probes), 2) or not np.all(np.isfinite(p))
                or np.any(p < 0) or np.any(p > 1)
                or not np.allclose(p.sum(axis=1), 1., rtol=0, atol=1e-10)):
            raise ValueError("Invalid candidate probabilities")
    for features in probes.tolist():
        result = candidate.predict(features)
        if (not all(math.isfinite(p) and 0 <= p <= 1 for p in
                    (result.proba, result.lgb_proba, result.nn_proba))
                or not math.isclose(result.proba, .6*result.lgb_proba + .4*result.nn_proba,
                                    rel_tol=0, abs_tol=1e-12)
                or not math.isclose(result.edge, result.proba-.5, rel_tol=0, abs_tol=1e-12)):
            raise ValueError("Invalid ensemble prediction")


class AtomicEnsemblePreview:
    """Single-writer, snapshot-pinned reader prototype; no public estimator refs.

    Published estimators are privately owned and never retrained by this class.
    Python privacy is by convention, not a security boundary. The per-generation
    lock serializes inference on that generation, not training or publication.
    """
    def __init__(self, audited_source):
        self._legacy = load_audited_source(audited_source)
        self._cold = self._legacy.DualModelEnsemble()
        self._epoch = uuid.uuid4().hex
        self._active = None
        self._state_lock = threading.Lock()
        self._training_lock = threading.Lock()
        self._cold_lock = threading.Lock()
        self._error = None

    def _snapshot(self):
        with self._state_lock:
            return self._active

    @property
    def generation(self):
        s = self._snapshot()
        return s.generation if s else None

    @property
    def is_ready(self):
        return self._snapshot() is not None

    @property
    def train_count(self):
        s = self._snapshot()
        return s.generation.number if s else 0

    @property
    def last_train_size(self):
        s = self._snapshot()
        return s.generation.sample_count if s else 0

    @property
    def last_train_time(self):
        s = self._snapshot()
        return s.generation.published_at if s else 0.

    @property
    def last_error(self):
        with self._state_lock:
            return self._error

    def status(self):
        s = self._snapshot()
        return (s.model if s else self._cold).status()

    def maybe_retrain(self, samples):
        # No queue, no concurrent candidates and no wait on a running trainer.
        if not self._training_lock.acquire(blocking=False):
            return False
        try:
            old = self._snapshot()
            if type(samples) is not list or len(samples) < MIN_SAMPLES:
                return False
            now = time.time()
            if not math.isfinite(now) or now < 0 or (old and now < old.generation.published_at):
                raise ValueError("Invalid training clock")
            if old and (len(samples)-old.generation.sample_count < self._legacy.RETRAIN_EVERY_SAMPLES
                        and now-old.generation.published_at < self._legacy.RETRAIN_EVERY_SECONDS):
                return False
            rows, digest = _copy_samples(samples)
            candidate = self._legacy.DualModelEnsemble()
            # Same audited fit implementation and configuration. No active state
            # or existing estimators supplied to it.
            candidate._train(rows)
            candidate.is_ready = True
            _validate_candidate(candidate, rows)
            published = time.time()
            if not math.isfinite(published) or published < now:
                raise ValueError("Invalid publication clock")
            number = old.generation.number+1 if old else 1
            candidate.last_train_size = len(rows)
            candidate.last_train_time = published
            candidate.train_count = number
            identity = Generation(self._epoch, number, uuid.uuid4().hex, SOURCE_SHA256,
                                  digest, len(rows), published)
            new = _Snapshot(identity, candidate, threading.Lock())
            with self._state_lock:
                self._active = new
                self._error = None
            return True
        except Exception as exc:
            # Fixed error class only, not arbitrary model/log/training payloads.
            with self._state_lock:
                self._error = type(exc).__name__
            return False
        finally:
            self._training_lock.release()

    def predict_attributed(self, features):
        s = self._snapshot()
        if s is None:
            with self._cold_lock:
                return AttributedPrediction(self._cold.predict(features), None)
        # A reference to s survives later publication, including while this
        # caller is queued on the same-generation inference lock.
        with s.inference_lock:
            result = s.model.predict(features)
        return AttributedPrediction(result, s.generation)

    def predict(self, features):
        return self.predict_attributed(features).prediction
