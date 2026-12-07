"""Offline training input validation; no provider or database dependencies."""
from datetime import datetime
from math import isfinite

def chronological_samples(samples):
    valid = {}
    for row in samples:
        try:
            ident = row["id"]
            if type(ident) is not int or ident <= 0:
                continue
            stamp = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                continue
            features = [float(v) for v in row["features"]]
            label = row["label"]
            if len(features) != 9 or not all(map(isfinite, features)) or type(label) is not int or label not in (0, 1):
                continue
            record = {"id": ident, "created_at": row["created_at"], "features": features, "label": label}
        except (KeyError, TypeError, AttributeError, OverflowError, ValueError):
            continue
        if ident in valid and valid[ident][1] != record:
            raise ValueError("Conflicting sample ID")
        valid[ident] = (stamp, record)
    return [r for _, r in sorted(valid.values(), key=lambda pair: (pair[0], pair[1]["id"]))]

def purged_train_indices(samples, validation_start, horizon_seconds, resolution_grace_seconds=10):
    """Exclude labels that could resolve at or after the first validation event.

    Historical rows store entry time, not actual resolution time. The existing
    tracker accepts outcomes up to horizon + 10 seconds after entry.
    """
    from datetime import timedelta
    if horizon_seconds <= 0 or resolution_grace_seconds < 0:
        raise ValueError("Invalid label duration")
    if not 0 < validation_start < len(samples):
        raise ValueError("Invalid validation boundary")
    stamps = [datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) for r in samples]
    if any(t.tzinfo is None or t.utcoffset() is None for t in stamps):
        raise ValueError("Timezone required")
    if any(a > b for a, b in zip(stamps, stamps[1:])):
        raise ValueError("Samples must be chronological")
    cutoff = stamps[validation_start]
    duration = timedelta(seconds=horizon_seconds + resolution_grace_seconds)
    return [i for i in range(validation_start) if stamps[i] + duration < cutoff]


def purged_cv_splits(samples, horizon_seconds, n_splits=3):
    """Expanding-window folds with a conservative temporal purge."""
    if n_splits < 2 or len(samples) <= n_splits:
        raise ValueError("Insufficient samples for CV")
    width = len(samples) // (n_splits + 1)
    for start in range(len(samples) - n_splits * width, len(samples), width):
        train = purged_train_indices(samples, start, horizon_seconds)
        validation = list(range(start, min(start + width, len(samples))))
        if not train or not validation:
            raise ValueError("Empty purged fold")
        if {samples[i]["label"] for i in train} != {0, 1} or {samples[i]["label"] for i in validation} != {0, 1}:
            raise ValueError("Both classes required in each calibration fold")
        yield train, validation
