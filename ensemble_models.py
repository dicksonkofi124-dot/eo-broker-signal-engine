from __future__ import annotations
import logging, time
from threading import Lock
from training_data import chronological_samples, purged_train_indices, purged_cv_splits
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger("EO_Scraping_Engine")
_lgb = _mlp = _lr = _scaler = _cal = _tscv = _logloss = _pipeline = None

def _ensure_deps():
    global _lgb, _mlp, _lr, _scaler, _cal, _tscv, _logloss, _pipeline
    if _lgb is None:
        import lightgbm as lgb
        _lgb = lgb
    if _mlp is None:
        from sklearn.calibration import CalibratedClassifierCV
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import log_loss
        from sklearn.model_selection import TimeSeriesSplit
        from sklearn.neural_network import MLPClassifier
        from sklearn.preprocessing import StandardScaler
        from sklearn.pipeline import make_pipeline
        _mlp, _lr, _scaler = MLPClassifier, LogisticRegression, StandardScaler
        _cal, _tscv, _logloss = CalibratedClassifierCV, TimeSeriesSplit, log_loss
        _pipeline = make_pipeline

N_FEATURES = 9
MIN_SAMPLES_TO_TRAIN = 450
RETRAIN_EVERY_SAMPLES = 250
RETRAIN_EVERY_SECONDS = 20 * 60
MIN_AGREEMENT_EDGE = 0.015
ENSEMBLE_WEIGHT_LGB = 0.60
ENSEMBLE_WEIGHT_NN = 0.40

@dataclass
class EnsemblePrediction:
    proba: float
    edge: float
    direction: int
    lgb_proba: Optional[float] = None
    nn_proba: Optional[float] = None
    agreement: bool = False
    confidence: str = "Low"
    detail: str = ""

@dataclass(frozen=True)
class ModelSnapshot:
    lgb_model: object
    nn_model: object
    sample_count: int
    trained_at: float
    version: int
    summary: str

class DualModelEnsemble:
    def __init__(self, horizon_seconds: int = 300) -> None:
        if horizon_seconds <= 0:
            raise ValueError("Invalid horizon")
        self.horizon_seconds = horizon_seconds
        self._snapshot = None
        self._training_lock = Lock()

    @property
    def is_ready(self) -> bool:
        return self._snapshot is not None

    def maybe_retrain(self, samples: list[dict]) -> bool:
        if not self._training_lock.acquire(blocking=False):
            return False
        try:
            samples = chronological_samples(samples)
            n = len(samples)
            if n < MIN_SAMPLES_TO_TRAIN:
                return False
            previous = self._snapshot
            if previous and n - previous.sample_count < RETRAIN_EVERY_SAMPLES and time.time() - previous.trained_at < RETRAIN_EVERY_SECONDS:
                return False
            lgb, nn, summary = self._train(samples)
            if lgb is None or nn is None:
                raise RuntimeError("Incomplete candidate")
            candidate = ModelSnapshot(lgb, nn, n, time.time(), 1 if previous is None else previous.version + 1, summary)
            self._snapshot = candidate
            logger.info("Calibrated ensemble retrained (#%s) on %s samples | %s", candidate.version, n, summary)
            return True
        except Exception as exc:
            logger.error("Ensemble retrain failed: %s", exc)
            return False
        finally:
            self._training_lock.release()

    def _train(self, samples: list[dict]):
        import numpy as np
        _ensure_deps()
        X = np.array([s["features"] for s in samples], dtype=np.float64)
        y = np.array([int(s["label"]) for s in samples], dtype=np.int32)
        if not np.all(np.isfinite(X)):
            raise ValueError("Non-finite training input")
        if len(y) < MIN_SAMPLES_TO_TRAIN:
            raise ValueError("Not enough clean samples")
        sw = np.linspace(0.5, 1.5, len(y))
        summary = "n/a"

        split = int(len(y) * 0.80)
        train = purged_train_indices(samples, split, self.horizon_seconds)
        vs = split
        if len(train) >= 30 and len(y) - vs >= 30 and len(set(y[train])) == 2:
            X_tr, y_tr, w_tr = X[train], y[train], sw[train]
            X_va, y_va = X[vs:], y[vs:]
            scaler = _scaler().fit(X_tr)
            Xs_tr, Xs_va = scaler.transform(X_tr), scaler.transform(X_va)
            maj = max(float(np.mean(y_va)), 1.0 - float(np.mean(y_va)))
            lr = _lr(C=0.5, max_iter=300).fit(Xs_tr, y_tr, sample_weight=w_tr)
            lr_p = lr.predict_proba(Xs_va)[:, -1]
            lr_acc, lr_ll = float(np.mean((lr_p >= 0.5) == y_va)), float(_logloss(y_va, np.clip(lr_p, 1e-5, 1 - 1e-5), labels=[0, 1]))
            lgb_v = _lgb.LGBMClassifier(n_estimators=100, max_depth=4, num_leaves=15, learning_rate=0.04, subsample=0.8, colsample_bytree=0.8, reg_alpha=0.5, reg_lambda=2.0, min_child_samples=40, random_state=42, verbosity=-1, n_jobs=1).fit(X_tr, y_tr, sample_weight=w_tr)
            nn_v = _mlp(hidden_layer_sizes=(32, 16), activation="relu", solver="adam", alpha=0.05, batch_size=64, learning_rate_init=0.001, max_iter=150, shuffle=False, random_state=42).fit(Xs_tr, y_tr)
            ens_p = ENSEMBLE_WEIGHT_LGB * lgb_v.predict_proba(X_va)[:, -1] + ENSEMBLE_WEIGHT_NN * nn_v.predict_proba(Xs_va)[:, -1]
            ens_acc, ens_ll = float(np.mean((ens_p >= 0.5) == y_va)), float(_logloss(y_va, np.clip(ens_p, 1e-5, 1 - 1e-5), labels=[0, 1]))
            summary = f"OOS(n={len(y_va)}, purge={self.horizon_seconds + 10}s): Ens={100*ens_acc:.1f}%/ll={ens_ll:.4f} vs LogReg={100*lr_acc:.1f}%/ll={lr_ll:.4f} Maj={100*maj:.1f}%"

        tscv = list(purged_cv_splits(samples, self.horizon_seconds))
        base_lgb = _lgb.LGBMClassifier(n_estimators=100, max_depth=4, num_leaves=15, learning_rate=0.04, subsample=0.8, colsample_bytree=0.8, reg_alpha=0.5, reg_lambda=2.0, min_child_samples=50, random_state=42, verbosity=-1, n_jobs=1)
        lgb_model = _cal(base_lgb, method="sigmoid", cv=tscv).fit(X, y, sample_weight=sw)
        base_nn = _mlp(hidden_layer_sizes=(32, 16), activation="relu", solver="adam", alpha=0.05, batch_size=64, learning_rate_init=0.001, max_iter=150, shuffle=False, random_state=42)
        nn_model = _cal(_pipeline(_scaler(), base_nn), method="sigmoid", cv=tscv).fit(X, y)
        return lgb_model, nn_model, summary

    def predict(self, features: list[float]) -> EnsemblePrediction:
        import numpy as np
        snapshot = self._snapshot
        if snapshot is None:
            return EnsemblePrediction(proba=0.5, edge=0.0, direction=0, detail="not ready")
        x = np.array(features, dtype=np.float64).reshape(1, -1)
        if x.shape != (1, N_FEATURES) or not np.all(np.isfinite(x)):
            return EnsemblePrediction(proba=0.5, edge=0.0, direction=0, detail="bad features")
        lgb_p = float(snapshot.lgb_model.predict_proba(x).ravel()[-1])
        nn_p = float(snapshot.nn_model.predict_proba(x).ravel()[-1])
        probs, weights = [], []
        if lgb_p is not None:
            probs.append(lgb_p); weights.append(ENSEMBLE_WEIGHT_LGB)
        if nn_p is not None:
            probs.append(nn_p); weights.append(ENSEMBLE_WEIGHT_NN)
        if not probs:
            return EnsemblePrediction(proba=0.5, edge=0.0, direction=0, detail="both failed")
        proba = sum(p * w for p, w in zip(probs, weights)) / sum(weights)
        edge = proba - 0.5
        agreement = bool(lgb_p is not None and nn_p is not None and ((lgb_p - 0.5) * (nn_p - 0.5) > 0) and abs(lgb_p - 0.5) >= MIN_AGREEMENT_EDGE and abs(nn_p - 0.5) >= MIN_AGREEMENT_EDGE)
        direction, confidence, ae = 0, "Low", abs(edge)
        if agreement and ae >= 0.035:
            direction, confidence = (1 if edge > 0 else -1), "High"
        elif agreement and ae >= 0.02:
            direction, confidence = (1 if edge > 0 else -1), "Medium"
        elif ae >= 0.04:
            direction, confidence = (1 if edge > 0 else -1), "Low"
        detail = f"lgb={lgb_p:.3f}" if lgb_p is not None else "lgb=n/a"
        detail += f" nn={nn_p:.3f} agree={agreement}" if nn_p is not None else f" nn=n/a agree={agreement}"
        return EnsemblePrediction(proba=proba, edge=edge, direction=direction, lgb_proba=lgb_p, nn_proba=nn_p, agreement=agreement, confidence=confidence, detail=detail)

    def status(self) -> str:
        snapshot = self._snapshot
        if snapshot is None:
            return "Ensemble(ready=False, trains=0, samples=0)"
        return f"Ensemble(ready=True, trains={snapshot.version}, samples={snapshot.sample_count}, LGB=yes, NN=yes) | {snapshot.summary}"
