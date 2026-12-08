"""Read-only live shadow report; sampled outcomes, never promotion evidence."""
import argparse
import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter
from paired_evaluation import score
from paired_uncertainty import uncertainty
from model_artifact import load

def iso(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat()

def report(db, models):
    result={"deployment_authorized":False,"independent_validation_verified":False,
            "outcome_source":"sampled market price, not broker settlement","pairs":[]}
    for h in sorted({m["manifest"]["horizon_seconds"] for m in models}):
        pair=[m for m in models if m["manifest"]["horizon_seconds"]==h]
        if len(pair)!=2: raise ValueError("Exactly two artifacts per horizon required")
        a,b=pair
        rows=db.execute("""SELECT f.decision,o.observed,o.label,o.status,
            f.probability,g.probability,f.recorded,g.recorded
            FROM shadow_forecasts f JOIN shadow_forecasts g
            ON f.epoch=g.epoch AND f.asset=g.asset AND f.decision=g.decision
            AND f.horizon=g.horizon LEFT JOIN shadow_outcomes o
            ON f.epoch=o.epoch AND f.asset=o.asset AND f.decision=o.decision AND f.horizon=o.horizon
            WHERE f.artifact=? AND g.artifact=? AND f.horizon=?
            ORDER BY f.decision,f.epoch,f.asset""",(a["artifact_id"],b["artifact_id"],h))
        counts=Counter(); sums=[[0.,0.,0.] for _ in range(3)]; selected=[]; last=float("-inf")
        for d,end,y,status,p,q,ra,rb in rows:
            counts["paired_windows"]+=1
            if status!="resolved" or y not in (0,1):
                counts["pending" if status is None else "tie_or_"+status]+=1
                continue
            if not (d<=ra<=d+1 and d<=rb<=d+1 and d+h<=end<=d+h+10):
                counts["invalid_timing"]+=1
                continue
            counts["binary_outcomes"]+=1
            for s,prob in zip(sums,(p,q,.5)):
                for i,v in enumerate(score(prob,y)): s[i]+=v
            if d<=last:
                counts["overlapping_excluded"]+=1
                continue
            selected.append(dict(predicted_at=iso(d),resolved_at=iso(end),label=y,
                champion_id=a["artifact_id"],challenger_id=b["artifact_id"],
                champion_probability=p,challenger_probability=q))
            last=end
        n=counts["binary_outcomes"]
        result["pairs"].append(dict(horizon=h,artifacts=[a["artifact_id"],b["artifact_id"]],
            counts=dict(counts),descriptive_metrics={name:dict(zip(("log_loss","brier","accuracy"),[v/n for v in s]))
                for name,s in zip(("first","second","neutral"),sums)} if n else None,
            evaluation=uncertainty(a,b,selected) if selected else None))
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database",required=True)
    p.add_argument("--artifact",action="append",required=True)
    a=p.parse_args()
    models=[load(f,expected_id=i) for f,i in (x.rsplit("=",1) for x in a.artifact)]
    db=sqlite3.connect(Path(a.database).resolve().as_uri()+"?mode=ro",uri=True)
    try:
        db.execute("BEGIN")
        print(json.dumps(report(db,models),indent=2,allow_nan=False))
    finally: db.close()

if __name__=="__main__": main()
