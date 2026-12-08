"""Local-only forward shadow receiver. Never publishes signals or places orders."""
import argparse
from collections import Counter
import json
import math
import os
import re
import socket
import sqlite3
import stat
import time
from pathlib import Path
from model_artifact import load, predict
from shadow_feed import FeatureBuffer, sampled_outcome

class Receiver:
    def __init__(self, db, models, allowed_ids, clock=time.time):
        self.db=db
        self.models=list(models)
        if not self.models or len({m["artifact_id"] for m in self.models})!=len(self.models):
            raise ValueError("Distinct frozen artifacts required")
        self.allowed=set(allowed_ids)
        self.clock=clock
        self.epoch=None
        self.sequence=None
        self.asset=None
        self.last=None
        self.dropped=None
        self.buffer=None
        self.pending={}
        self.last_decision=None
        self.samples=[]
        self.last_tick=None
        self.last_sample=None
        self.health=Counter()
        db.executescript("""
        CREATE TABLE IF NOT EXISTS shadow_forecasts(
            epoch TEXT, asset INTEGER, decision REAL, horizon INTEGER,
            artifact TEXT, probability REAL, entry REAL, recorded REAL,
            PRIMARY KEY(epoch,asset,decision,artifact));
        CREATE TABLE IF NOT EXISTS shadow_outcomes(
            epoch TEXT, asset INTEGER, decision REAL, horizon INTEGER,
            observed REAL, sample_at REAL, exit REAL, label INTEGER, status TEXT,
            PRIMARY KEY(epoch,asset,decision,horizon));
        """)
        # Unresolved records from a prior process cannot be reconstructed.
        with db:
            db.execute("""INSERT OR IGNORE INTO shadow_outcomes
            SELECT DISTINCT epoch,asset,decision,horizon,?,NULL,NULL,NULL,'restart'
            FROM shadow_forecasts""",(clock(),))

    def health_report(self):
        ticks=self.buffer.ticks if self.buffer is not None else ()
        return dict(self.health, asset_id=self.asset, sequence=self.sequence,
                    sender_dropped=self.dropped, buffer_ticks=len(ticks),
                    coverage_seconds=round(ticks[-1][0]-ticks[0][0],2) if len(ticks)>1 else 0,
                    last_event_age_seconds=round(self.clock()-self.last,2) if self.last is not None else None,
                    pending_windows=len(self.pending))

    def invalidate(self, reason):
        if self.buffer is not None or self.pending:
            self.health[reason]+=1
        with self.db:
            for (decision,horizon),entry in self.pending.items():
                self.db.execute("INSERT INTO shadow_outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                    (self.epoch,self.asset,decision,horizon,self.clock(),None,None,None,reason))
        self.pending.clear()
        self.samples=[]
        self.buffer=None
        self.last_tick=None
        self.last_sample=None
        self.last_decision=None

    def ingest(self, raw):
        self.health['received']+=1
        try:
            e=json.loads(raw)
            if e["version"]!=1 or e["source"]!="ws" or e["kind"] not in ("tick","sample"):
                raise ValueError("protocol")
            epoch,seq,asset,drop=e["epoch"],e["sequence"],e["asset_id"],e["dropped"]
            if not isinstance(epoch,str) or not re.fullmatch("[0-9a-f]{32}",epoch):
                raise ValueError("epoch")
            if any(type(x) is not int for x in (seq,asset,drop)) or seq<1 or drop<0 or asset not in self.allowed:
                raise ValueError("identity")
            t,p,c=e["timestamp"],e["price"],e["captured_at"]
            now=self.clock()
            if any(type(x) not in (int,float) or not math.isfinite(x) for x in (t,p,c)):
                raise ValueError("numeric")
            if not (0<t<=now+0.25 and now-t<=5 and 1<=p<=1.18 and 0<=t-c<=5):
                raise ValueError("freshness")
            if e["kind"]=="tick" and c!=t:
                raise ValueError("tick capture")
        except (ValueError,KeyError,TypeError,OverflowError):
            self.invalidate("invalid_event")
            self.sequence=None
            self.health['rejected']+=1
            return False
        if self.epoch is not None and (epoch!=self.epoch or asset!=self.asset or
            self.sequence is None or seq!=self.sequence+1 or drop!=self.dropped or
            t<self.last or t-self.last>20):
            self.invalidate("stream_discontinuity")
        self.epoch,self.sequence,self.asset,self.dropped,self.last=epoch,seq,asset,drop,t
        if self.buffer is None:
            self.buffer=FeatureBuffer(str(asset))
        if e["kind"]=="tick":
            if self.last_tick is not None and t-self.last_tick>20:
                self.invalidate("tick_gap")
                self.buffer=FeatureBuffer(str(asset))
            self.last_tick=t
            before=self.buffer.last_price
            try:
                accepted=self.buffer.ingest(str(asset),float(t),float(p))
            except ValueError:
                self.invalidate("invalid_tick")
                return False
            if (not accepted and self.buffer.last_price is None) or (before and abs(math.log(p/before))>.001):
                self.invalidate("tick_discontinuity")
                return False
            self.health['ticks_accepted' if accepted else 'ticks_duplicate']+=1
            return True
        if self.samples and t<=self.samples[-1][0]:
            self.invalidate("sample_order")
            return False
        if self.last_sample is not None and t-self.last_sample>3.5:
            self.invalidate("sample_gap")
            return False
        self.health['samples_accepted']+=1
        self.last_sample=t
        self.samples.append((float(t),float(p)))
        self.samples=[s for s in self.samples if s[0]>=t-320]
        # Wait until the complete +/-3 second sample window has passed.
        for (decision,horizon),entry in list(self.pending.items()):
            due=decision+horizon
            if t<due+3: continue
            outcome=sampled_outcome(self.samples,entry,due) if t<=due+10 else None
            with self.db:
                self.db.execute("INSERT INTO shadow_outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                    (epoch,asset,decision,horizon,now,
                     outcome["sample_at"] if outcome else None,
                     outcome["exit_price"] if outcome else None,
                     outcome["label"] if outcome else None,
                     "resolved" if outcome else "missing_sample"))
            self.health['resolved' if outcome else 'missing_outcome']+=1
            del self.pending[(decision,horizon)]
        return True

    def decide(self):
        now=self.clock()
        decision=math.floor(now/60)*60
        if self.buffer is None or self.last is None or now-self.last>5 or now-decision>1:
            return
        if self.last_decision==decision:
            return
        self.last_decision=decision
        if self.last_tick is None or now-self.last_tick>5:
            return
        snapshot=self.buffer.snapshot(float(decision))
        if snapshot is None: return
        entry,features=snapshot
        records=[]
        from model_registry import utc
        for m in self.models:
            h=m["manifest"]["horizon_seconds"]
            if h not in (180,300) or decision<=utc(m["manifest"]["training_end"]).timestamp():
                raise ValueError("artifact horizon or cutoff")
            p=predict(m,{k:features[k] for k in m["manifest"]["features"]})
            records.append((self.epoch,self.asset,decision,h,m["artifact_id"],p,entry,now))
        with self.db:
            self.db.executemany("INSERT INTO shadow_forecasts VALUES(?,?,?,?,?,?,?,?)",records)
        self.health['forecasts']+=len(records)
        for r in records:
            self.pending[(decision,r[3])]=entry

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--socket",required=True)
    p.add_argument("--database",required=True)
    p.add_argument("--artifact",action="append",required=True,help="path=expected_artifact_id")
    p.add_argument("--asset-id",action="append",required=True,type=int)
    a=p.parse_args()
    os.umask(0o077)
    path=Path(a.socket)
    if not path.is_absolute(): raise ValueError("Absolute socket path required")
    info=path.parent.stat()
    if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
        raise ValueError("Socket directory must be owner-only")
    if path.exists() or path.is_symlink(): raise FileExistsError(path)
    models=[load(f,expected_id=i) for f,i in (x.rsplit("=",1) for x in a.artifact)]
    db=sqlite3.connect(a.database)
    sock=socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)
    bound=False
    try:
        sock.bind(str(path))
        bound=True
        sock.settimeout(.2)
        receiver=Receiver(db,models,a.asset_id)
        print("Shadow receiver ready; no signal publishing",flush=True)
        next_report=time.monotonic()+30
        while True:
            if time.monotonic()>=next_report:
                print("Shadow health: "+json.dumps(receiver.health_report(),sort_keys=True),flush=True)
                next_report=time.monotonic()+30
            receiver.decide()
            try: data=sock.recv(4096)
            except socket.timeout:
                if receiver.last is not None and receiver.clock()-receiver.last>5:
                    receiver.invalidate("stale_stream")
                continue
            receiver.ingest(data)
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        db.close()
        if bound and path.is_socket(): path.unlink()

if __name__=="__main__": main()
