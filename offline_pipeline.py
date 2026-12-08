"""Offline training and historical replay CLI. Never connects to live services."""
import argparse
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import numpy as np
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression
from eo_tick_research import load_ticks, replay
from model_registry import manifest, utc
from sklearn_export import export_logistic
from model_artifact import save, predict
from paired_uncertainty import uncertainty

FEATURES = [f"f{i}" for i in range(18)]

def iso(t):
    return datetime.fromtimestamp(float(t), timezone.utc).isoformat()

def train_and_replay(data, horizon, cutoff, source_commit):
    """Freeze two predeclared feature variants at cutoff. Historical data only."""
    cutoff_ts = utc(cutoff).timestamp()
    data = data[data.h == horizon].sort_values("t")
    train = data[(data.end < cutoff_ts) & data.y.isin([0, 1])]
    if len(train) < 300 or train.y.nunique() != 2:
        raise ValueError("Insufficient training data")
    if not np.isfinite(train[FEATURES].to_numpy()).all():
        raise ValueError("Nonfinite training features")
    fingerprint = hashlib.sha256(train[["t","end","h","y",*FEATURES]].to_csv(index=False,float_format="%.17g").encode()).hexdigest()
    artifacts = []
    for cols in (FEATURES, FEATURES[:15]):
        params = {"C": .1, "max_iter": 300}
        pipe = make_pipeline(StandardScaler(), LogisticRegression(**params)).fit(train[cols], train.y)
        m = manifest(algorithm="logistic", horizon_seconds=horizon, features=cols, parameters=params,
                     training_end=cutoff, data_sha256=fingerprint, source_commit=source_commit)
        artifacts.append(export_logistic(pipe,m))
    rows = []; ties = 0; overlaps = 0; last = cutoff_ts
    for row in data[data.t > cutoff_ts].itertuples(index=False):
        if row.t <= last:
            overlaps += 1
            continue
        last = row.end
        if row.y == -1:
            ties += 1
            continue
        if row.y not in (0,1):
            raise ValueError("Invalid outcome")
        p = [predict(a,{f:float(getattr(row,f)) for f in a["manifest"]["features"]}) for a in artifacts]
        rows.append(dict(predicted_at=iso(row.t),resolved_at=iso(row.end),label=int(row.y),
                         champion_id=artifacts[0]["artifact_id"],challenger_id=artifacts[1]["artifact_id"],
                         champion_probability=p[0],challenger_probability=p[1]))
    report={"training_n":len(train),"evaluation_n":len(rows),"ties":ties,"overlaps":overlaps,
            "historical_replay_only":True,"deployment_authorized":False,
            "evaluation":uncertainty(*artifacts,rows) if rows else None}
    return artifacts,report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ticks",required=True)
    p.add_argument("--output",required=True)
    p.add_argument("--source-commit",required=True)
    p.add_argument("--cutoff",required=True)
    p.add_argument("--horizon",type=int,choices=[180,300],default=300)
    a=p.parse_args()
    ticks,counts=load_ticks(a.ticks)
    data=replay(ticks,(a.horizon,))
    models,report=train_and_replay(data,a.horizon,a.cutoff,a.source_commit)
    out=Path(a.output)
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    for model in models: save(out/(model["artifact_id"]+".json"),model)
    report["artifact_ids"]=[m["artifact_id"] for m in models]
    report["integrity"]=counts
    (out/"report.json").write_text(json.dumps(report,indent=2,allow_nan=False))
    print(json.dumps(report,indent=2,allow_nan=False))

if __name__=="__main__": main()
