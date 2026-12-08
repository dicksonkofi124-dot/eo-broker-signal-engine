"""Paired offline comparison; never deploys or emits trading signals."""
import math
from datetime import timedelta
from model_registry import utc
from model_artifact import validate, number

def score(p, label):
    p = number(p)
    if not 0 <= p <= 1 or type(label) is not int or label not in (0, 1):
        raise ValueError("Invalid probability or binary outcome")
    q = min(max(p, 1e-15), 1-1e-15)
    return (-math.log(q if label else 1-q), (p-label)**2, int((p >= .5) == bool(label)))

def compare(champion, challenger, rows):
    validate(champion)
    validate(challenger)
    if champion["artifact_id"] == challenger["artifact_id"]:
        raise ValueError("Candidates must differ")
    a,b = champion["manifest"], challenger["manifest"]
    if a["horizon_seconds"] != b["horizon_seconds"]:
        raise ValueError("Horizons must match")
    cutoff = max(utc(a["training_end"]), utc(b["training_end"]))
    previous_end = cutoff
    sums = {k:[0.,0.,0.] for k in ("champion","challenger","neutral")}
    n = 0
    for row in rows:
        start,end = utc(row["predicted_at"]),utc(row["resolved_at"])
        if start <= previous_end or end < start + timedelta(seconds=a["horizon_seconds"]) or end > start + timedelta(seconds=a["horizon_seconds"]+10):
            raise ValueError("Overlapping, pre-cutoff or invalid evaluation window")
        if row["champion_id"] != champion["artifact_id"] or row["challenger_id"] != challenger["artifact_id"]:
            raise ValueError("Prediction attribution mismatch")
        if type(row["label"]) is not int or row["label"] not in (0,1):
            raise ValueError("Only resolved binary outcomes accepted")
        for name,p in (("champion",row["champion_probability"]),("challenger",row["challenger_probability"]),("neutral",.5)):
            for i,v in enumerate(score(p,row["label"])):
                sums[name][i] += v
        previous_end=end
        n+=1
    if not n:
        raise ValueError("Empty evaluation")
    metrics={k:dict(zip(("log_loss","brier","accuracy"),(v/n for v in vals))) for k,vals in sums.items()}
    return {"n":n,"champion_id":champion["artifact_id"],"challenger_id":challenger["artifact_id"],"metrics":metrics,
            "challenger_minus_champion_log_loss":metrics["challenger"]["log_loss"]-metrics["champion"]["log_loss"],
            "independent_validation_verified":False,"deployment_authorized":False}
