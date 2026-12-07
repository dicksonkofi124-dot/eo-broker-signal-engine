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
