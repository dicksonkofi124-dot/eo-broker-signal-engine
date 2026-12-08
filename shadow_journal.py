"""Offline shadow predictions. No broker, network, or signal publishing."""
import sqlite3
from datetime import timedelta
from model_registry import utc
from model_artifact import predict, validate, number

class Journal:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS forecasts(
          asset TEXT NOT NULL, predicted_at TEXT NOT NULL, horizon INTEGER NOT NULL,
          artifact_id TEXT NOT NULL, probability REAL NOT NULL, entry REAL NOT NULL,
          PRIMARY KEY(asset,predicted_at,horizon,artifact_id));
        CREATE TABLE IF NOT EXISTS outcomes(
          asset TEXT NOT NULL, predicted_at TEXT NOT NULL,horizon INTEGER NOT NULL,
          resolved_at TEXT NOT NULL, exit_price REAL NOT NULL,
          PRIMARY KEY(asset,predicted_at,horizon));
        """)
    def close(self):
        self.db.close()
    def record(self,asset,at,entry,artifact,features):
        validate(artifact)
        if not isinstance(asset,str) or not asset.strip():
            raise ValueError("Asset required")
        at=utc(at)
        m=artifact["manifest"]
        if at <= utc(m["training_end"]):
            raise ValueError("Forecast precedes training cutoff")
        price=number(entry)
        if price<=0: raise ValueError("Invalid price")
        p=predict(artifact,features)
        key=(asset,at.isoformat(),m["horizon_seconds"])
        with self.db:
            if self.db.execute("SELECT 1 FROM outcomes WHERE asset=? AND predicted_at=? AND horizon=?",key).fetchone():
                raise ValueError("Window already resolved")
            entries=self.db.execute("SELECT DISTINCT entry FROM forecasts WHERE asset=? AND predicted_at=? AND horizon=?",key).fetchall()
            if any(x[0]!=price for x in entries): raise ValueError("Inconsistent entry")
            self.db.execute("INSERT INTO forecasts VALUES (?,?,?,?,?,?)",(*key,artifact["artifact_id"],p,price))
        return p
    def resolve(self,asset,at,horizon,resolved_at,exit_price):
        start,end=utc(at),utc(resolved_at)
        if type(horizon) is not int or horizon<=0 or not start+timedelta(seconds=horizon)<=end<=start+timedelta(seconds=horizon+10):
            raise ValueError("Invalid resolution time")
        price=number(exit_price)
        if price<=0: raise ValueError("Invalid price")
        key=(asset,start.isoformat(),horizon)
        with self.db:
            if not self.db.execute("SELECT 1 FROM forecasts WHERE asset=? AND predicted_at=? AND horizon=?",key).fetchone():
                raise ValueError("Unknown forecast window")
            self.db.execute("INSERT INTO outcomes VALUES (?,?,?,?,?)",(*key,end.isoformat(),price))
    def paired(self,asset,horizon,champion_id,challenger_id):
        if champion_id==challenger_id: raise ValueError("Distinct candidates required")
        records=self.db.execute("""
        SELECT a.predicted_at,o.resolved_at,a.probability,b.probability,a.entry,o.exit_price
        FROM forecasts a JOIN forecasts b ON a.asset=b.asset AND a.predicted_at=b.predicted_at AND a.horizon=b.horizon
        JOIN outcomes o ON a.asset=o.asset AND a.predicted_at=o.predicted_at AND a.horizon=o.horizon
        WHERE a.asset=? AND a.horizon=? AND a.artifact_id=? AND b.artifact_id=?
        ORDER BY a.predicted_at
        """,(asset,horizon,champion_id,challenger_id))
        rows=[]; ties=0; overlaps=0; last=None
        for start,end,p,q,entry,exit_price in records:
            if last is not None and utc(start)<=last:
                overlaps+=1; continue
            last=utc(end)
            if entry==exit_price:
                ties+=1; continue
            rows.append(dict(predicted_at=start,resolved_at=end,champion_id=champion_id,
                challenger_id=challenger_id,champion_probability=p,challenger_probability=q,label=int(exit_price>entry)))
        return {"rows":rows,"ties":ties,"overlaps":overlaps}
