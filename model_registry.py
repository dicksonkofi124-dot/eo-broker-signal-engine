"""Offline experiment registry. No executable model deserialization or live routing."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from datetime import datetime, timezone

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

def utc(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Timezone required")
    return stamp.astimezone(timezone.utc)

def manifest(*, algorithm, horizon_seconds, features, parameters, training_end, data_sha256, source_commit):
    if not isinstance(algorithm, str) or not algorithm.strip():
        raise ValueError("Algorithm required")
    if type(horizon_seconds) is not int or horizon_seconds <= 0:
        raise ValueError("Invalid horizon")
    if not features or any(not isinstance(x, str) or not x.strip() for x in features) or len(set(features)) != len(features):
        raise ValueError("Invalid feature schema")
    if not isinstance(parameters, dict):
        raise ValueError("Parameters must be a mapping")
    if not re.fullmatch(r"[0-9a-f]{64}", data_sha256) or not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("Invalid provenance digest")
    payload = {"schema_version": 1, "algorithm": algorithm, "horizon_seconds": horizon_seconds,
               "features": list(features), "parameters": parameters, "training_end": utc(training_end).isoformat(),
               "data_sha256": data_sha256, "source_commit": source_commit}
    return {"model_id": hashlib.sha256(canonical(payload)).hexdigest(), **json.loads(canonical(payload))}

def verify(record):
    payload = dict(record)
    model_id = payload.pop("model_id")
    if not re.fullmatch(r"[0-9a-f]{64}", model_id):
        raise ValueError("Invalid model ID")
    if hashlib.sha256(canonical(payload)).hexdigest() != model_id:
        raise ValueError("Manifest integrity failure")
    version = payload.pop("schema_version")
    if version != 1 or manifest(**payload) != record:
        raise ValueError("Invalid manifest")

class Registry:
    """Immutable-by-convention JSON manifests, published with atomic rename.

    Store in a private local directory. This does not persist fitted estimators
    or authorize a deployment. Concurrent identical writers are harmless.
    """
    def __init__(self, directory):
        self.directory = Path(directory)

    def save(self, record):
        verify(record)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.directory / (record["model_id"] + ".json")
        if path.exists():
            if self.load(record["model_id"]) != record:
                raise ValueError("Conflicting manifest")
            return path
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".manifest-")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(canonical(record))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return path

    def load(self, model_id):
        if not re.fullmatch(r"[0-9a-f]{64}", model_id):
            raise ValueError("Invalid model ID")
        record = json.loads((self.directory / (model_id + ".json")).read_text())
        verify(record)
        if record["model_id"] != model_id:
            raise ValueError("Manifest filename mismatch")
        return record
