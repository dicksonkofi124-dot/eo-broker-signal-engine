"""Bounded read-only recent forecast and outcome view."""
import sqlite3
from pathlib import Path
import math
from datetime import datetime, timezone

def recent(path):
    db=sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)
    try:
        db.execute("PRAGMA query_only=ON")
        db.row_factory=sqlite3.Row
        db.execute("BEGIN")
        rows=[]
        for h in (180,300):
            for r in db.execute("""SELECT f.epoch,f.asset,f.decision,f.horizon,f.artifact,
                f.probability,f.entry,f.recorded,o.status,o.label,o.exit,o.observed
                FROM shadow_forecasts f LEFT JOIN shadow_outcomes o
                ON f.epoch=o.epoch AND f.asset=o.asset AND f.decision=o.decision AND f.horizon=o.horizon
                WHERE f.horizon=? ORDER BY f.decision DESC,f.artifact LIMIT 120""",(h,)):
                item=dict(r)
                item["status"]=item["status"] or "pending"
                if any(isinstance(v,float) and not math.isfinite(v) for v in item.values()):
                    continue
                rows.append(item)
        return rows
    finally:
        db.close()
