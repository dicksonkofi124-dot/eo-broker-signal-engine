"""Pure shadow inference buffer. No network, broker imports, signals or orders.

The source adapter must establish asset identity and trustworthy capture time.
A historical archive without asset IDs cannot provide that evidence.
"""
from collections import deque
from datetime import datetime, timezone
import math

import numpy as np
from eo_tick_research import features_at
from model_artifact import number, predict, validate
from model_registry import utc


class FeatureBuffer:
    """Single verified asset, strictly chronological tick input."""
    def __init__(self, asset_id):
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ValueError("Explicit asset ID required")
        self.asset_id = asset_id
        self.ticks = deque()
        self.last_ts = None
        self.last_price = None

    def ingest(self, asset_id, timestamp, price):
        if asset_id != self.asset_id:
            self.ticks.clear()
            self.last_price = None
            raise ValueError("Asset identity mismatch")
        t = number(timestamp)
        if t <= 0:
            raise ValueError("Invalid timestamp")
        if self.last_ts is not None and t < self.last_ts:
            self.ticks.clear()
            self.last_price = None
            raise ValueError("Out-of-order tick")
        try:
            p = number(price)
            if not 1 <= p <= 1.18:
                raise ValueError("Price outside research range")
        except (ValueError, TypeError, OverflowError):
            self.ticks.clear()
            self.last_ts = t
            self.last_price = None
            return False
        if self.last_ts == t:
            if self.last_price == p:
                return False
            self.ticks.clear()
            self.last_price = None
            return False
        if self.last_price is None or t - self.last_ts > 20 or abs(math.log(p/self.last_price)) > .001:
            self.ticks.clear()
        self.ticks.append((t,p))
        self.last_ts, self.last_price = t,p
        while self.ticks and self.ticks[0][0] < t-925:
            self.ticks.popleft()
        return True

    def snapshot(self, timestamp):
        now = number(timestamp)
        if now % 60 != 0:
            raise ValueError("Decision must lie on 60-second research grid")
        if not self.ticks or now < self.ticks[-1][0]:
            return None
        t,p = np.asarray(self.ticks, dtype=float).T
        snapshot = features_at(t,p,now)
        if snapshot is None:
            return None
        entry, values = snapshot
        return entry, {f"f{i}":float(v) for i,v in enumerate(values)}

    def forecast(self, timestamp, artifact):
        validate(artifact)
        now = number(timestamp)
        at = datetime.fromtimestamp(now, timezone.utc)
        if at <= utc(artifact["manifest"]["training_end"]):
            raise ValueError("Forecast not after training cutoff")
        snapshot = self.snapshot(now)
        if snapshot is None:
            return None
        price,features = snapshot
        names = artifact["manifest"]["features"]
        if not set(names) <= set(features):
            raise ValueError("Artifact features not supported")
        p = predict(artifact,{name:features[name] for name in names})
        return {"asset_id":self.asset_id,"predicted_at":at.isoformat(),
                "entry_price":price,"artifact_id":artifact["artifact_id"],
                "horizon_seconds":artifact["manifest"]["horizon_seconds"],
                "probability_up":p,"deployment_authorized":False}


def sampled_outcome(samples, entry_price, due_timestamp):
    """Mirror the production closest-sampled-price rule for a supplied history.

    This is a diagnostic helper, not the historical replay's settlement rule.
    Samples must be the actual history visible to the production resolver.
    The caller supplies capture time and provenance; no broker settlement proof.
    """
    entry = number(entry_price)
    due = number(due_timestamp)
    if entry <= 0 or due <= 0:
        raise ValueError("Invalid entry or due time")
    best = None
    previous = None
    for t,p in samples:
        t,p = number(t),number(p)
        if t <= 0 or p <= 0 or (previous is not None and t <= previous):
            raise ValueError("Invalid sampled history")
        previous = t
        if abs(t-due) <= 3:
            rank = (abs(t-due),-t)
            if best is None or rank < best[0]:
                best = (rank,t,p)
    if best is None:
        return None
    _,t,p = best
    return {"sample_at":t,"exit_price":p,
            "label":-1 if round(p,5)==round(entry,5) else int(p>entry)}
