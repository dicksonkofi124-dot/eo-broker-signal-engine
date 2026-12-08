"""Non-executable JSON format for standardized binary logistic research models."""
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path
from model_registry import canonical, verify

def number(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("Expected finite number")
    return float(value)

def make_artifact(manifest, *, coefficients, intercept, means, scales):
    verify(manifest)
    if manifest["algorithm"] != "logistic":
        raise ValueError("Unsupported algorithm")
    n = len(manifest["features"])
    vectors = {}
    for name, values in (("coefficients", coefficients), ("means", means), ("scales", scales)):
        if len(values) != n:
            raise ValueError("Feature dimension mismatch")
        vectors[name] = [number(v) for v in values]
    if any(x <= 0 for x in vectors["scales"]):
        raise ValueError("Scale must be positive")
    payload = {"format_version": 1, "manifest": manifest, "intercept": number(intercept), **vectors}
    return {**payload, "artifact_id": hashlib.sha256(canonical(payload)).hexdigest()}

def validate(artifact):
    payload = dict(artifact)
    digest = payload.pop("artifact_id")
    if hashlib.sha256(canonical(payload)).hexdigest() != digest:
        raise ValueError("Artifact integrity failure")
    if payload.pop("format_version") != 1:
        raise ValueError("Unknown format")
    if make_artifact(**payload) != artifact:
        raise ValueError("Invalid artifact")

def predict(artifact, features):
    validate(artifact)
    names = artifact["manifest"]["features"]
    if set(features) != set(names):
        raise ValueError("Feature schema mismatch")
    terms = [c * ((number(features[k]) - m) / s) for k,c,m,s in zip(names, artifact["coefficients"], artifact["means"], artifact["scales"])]
    z = math.fsum([artifact["intercept"], *terms])
    if not math.isfinite(z):
        raise ValueError("Nonfinite score")
    return 1.0 / (1.0 + math.exp(-z)) if z >= 0 else math.exp(z) / (1.0 + math.exp(z))

def save(path, artifact):
    validate(artifact)
    path = Path(path)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".artifact-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(canonical(artifact))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def load(path, *, expected_id):
    with Path(path).open("rb") as stream:
        raw = stream.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("Artifact too large")
    artifact = json.loads(raw)
    validate(artifact)
    if artifact["artifact_id"] != expected_id:
        raise ValueError("Unexpected artifact identity")
    return artifact
