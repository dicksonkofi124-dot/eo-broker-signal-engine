"""Integrated offline prediction evidence. No live binding or deployment authority.

Consumes the existing V2 sanitized market events, exact timestamped windows and
pinned atomic/logistic inference receipts. Stores only research forecasts in a
new private journal; never adopts or modifies the existing V3 databases.
"""
from __future__ import annotations
from collections import deque
from contextlib import closing
from dataclasses import asdict, dataclass
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
import uuid
from v3_identity_telemetry import OfflineSessionTrace, time_value
from v3_candidate_adapter import ARTIFACT, FILE_SHA, FrozenPredictor, features as candidate_features
from v3_probability_attribution import vector, digest
from v3_atomic_ensemble import AtomicEnsemblePreview
from v3_logistic_attribution import OfflineLogisticAttribution

MODE = 'OFFLINE_INTEGRATED_EVIDENCE_V1'
DB_NAME = 'integrated-evidence.sqlite3'
GRID = 660
HORIZON = 300
PURPOSES = frozenset({'execution_ensemble', 'learning_ensemble', 'execution_logistic', 'tracker_logistic'})


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False)


def private_file(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                'private regular file required')
    except BaseException:
        os.close(fd)
        raise
    return fd


class EvidenceJournal:
    """Cooperative single writer, durable SQLite commit, terminal restart voids.

    Logical times are injected for offline replay. A durable commit is not an
    attestation of wall-clock time, live provider identity or power-loss behavior.
    """
    def __init__(self, path, anchor, *, create=False, clock=time.time):
        self.clock, self.anchor, self.last = clock, anchor, 0.
        self.db = self.lock = None
        now = self.now()
        path = Path(path)
        require(path.is_absolute() and path.name == DB_NAME and path.parent.resolve() == path.parent,
                'dedicated absolute journal path required')
        info = path.parent.stat()
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                'private journal directory required')
        require(type(anchor) is int and anchor > 0 and anchor % 60 == 0,
                'fixed minute anchor required')
        if create:
            require(now < anchor, 'declare grid before first slot')
        try:
            self.lock = private_file(path.with_name(DB_NAME + '.writer.lock'), os.O_RDWR | os.O_CREAT)
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fd = private_file(path, os.O_RDWR | (os.O_CREAT | os.O_EXCL if create else 0))
            os.close(fd)
            if not create:
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as ro:
                    marker = ro.execute('SELECT mode,anchor,created FROM metadata').fetchall()
                    require(len(marker)==1 and marker[0][:2]==(MODE,anchor) and marker[0][2]<anchor,
                            'journal identity mismatch')
                    latest = ro.execute('SELECT MAX(t) FROM (SELECT recorded AS t FROM forecasts UNION ALL SELECT observed FROM outcomes UNION ALL SELECT created FROM metadata UNION ALL SELECT attempted FROM attempts)').fetchone()[0]
                    require(now >= latest, 'reopen clock reversal')
            self.db = sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=2)
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('PRAGMA journal_mode=DELETE')
            if create:
                self.db.executescript('''CREATE TABLE metadata(mode TEXT, anchor INTEGER, created REAL);
                CREATE TABLE forecasts(id TEXT PRIMARY KEY, slot INTEGER, purpose TEXT, recorded REAL,
                    due REAL, entry REAL, evidence TEXT, UNIQUE(slot,purpose));
                CREATE TABLE outcomes(id TEXT PRIMARY KEY REFERENCES forecasts(id), observed REAL,
                    status TEXT NOT NULL, sample_at REAL, exit_price REAL, label INTEGER);
                CREATE TABLE epochs(epoch TEXT PRIMARY KEY);
                CREATE TABLE attempts(slot INTEGER, purpose TEXT, attempted REAL, PRIMARY KEY(slot,purpose));''')
                with self.db:
                    self.db.execute('INSERT INTO metadata VALUES(?,?,?)',(MODE,anchor,now))
            else:
                self.void_all('restart')
        except BaseException:
            self.close(); raise

    def now(self):
        t = self.clock()
        require(time_value(t) and t >= self.last, 'journal clock reversal')
        self.last = t
        return t

    def claim_epoch(self, epoch):
        with self.db:
            self.db.execute('INSERT INTO epochs VALUES(?)',(epoch,))

    def pending(self):
        return self.db.execute('SELECT f.id,f.due,f.entry,f.evidence FROM forecasts f LEFT JOIN outcomes o USING(id) WHERE o.id IS NULL').fetchall()

    def void_all(self, reason):
        now = self.now()
        with self.db:
            self.db.execute('INSERT INTO outcomes(id,observed,status) SELECT f.id,?,? FROM forecasts f LEFT JOIN outcomes o USING(id) WHERE o.id IS NULL',(now,'VOID:'+reason))

    def reserve(self, slot, purpose):
        now=self.now()
        require(type(slot) is int and purpose in PURPOSES and slot>=self.anchor and (slot-self.anchor)%GRID==0 and slot<=now<=slot+1, "invalid slot reservation")
        with self.db:
            cur=self.db.execute("INSERT OR IGNORE INTO attempts VALUES(?,?,?)",(slot,purpose,now))
        return cur.rowcount==1

    def commit(self, slot, purpose, due, entry, payload):
        now = self.now()
        require(type(slot) is int and purpose in PURPOSES and slot >= self.anchor and (slot-self.anchor)%GRID==0 and slot<=now<=slot+1,
                'outside predeclared decision slot')
        require(type(entry) in (int,float) and math.isfinite(entry) and 1<=entry<=1.18, 'invalid entry')
        require(due == slot+HORIZON and now<due-3, 'late forecast')
        require(self.db.execute('SELECT 1 FROM attempts WHERE slot=? AND purpose=?',(slot,purpose)).fetchone(), 'unreserved slot')
        ident=uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO forecasts VALUES(?,?,?,?,?,?,?)',
                            (ident,slot,purpose,now,due,entry,encoded(payload)))
        return ident

    def settle(self, ident, due, entry, samples):
        now=self.now()
        stored = self.db.execute('SELECT due,entry FROM forecasts WHERE id=?',(ident,)).fetchone()
        require(stored is not None and stored == (due,entry), 'forecast settlement mismatch')
        require(due+3<=now<=due+10, 'settlement time')
        samples=list(samples)
        require(all(time_value(t) and t<=now and type(p) in (int,float) and math.isfinite(p) and 1<=p<=1.18 for t,p in samples), 'invalid settlement sample')
        require(all(a[0]<b[0] for a,b in zip(samples,samples[1:])), 'unordered or duplicate settlement sample')
        eligible=[(t,p) for t,p in samples if due-3<=t<=due+3]
        if eligible:
            t,p=min(eligible,key=lambda x:(abs(x[0]-due),-x[0]))
            label=-1 if round(p,5)==round(entry,5) else int(round(p,5)>round(entry,5))
            values=(ident,now,'resolved',t,p,label)
        else:
            values=(ident,now,'VOID:missing_sample',None,None,None)
        with self.db:
            self.db.execute('INSERT INTO outcomes VALUES(?,?,?,?,?,?)',values)

    def report(self):
        total=self.db.execute('SELECT COUNT(*) FROM forecasts').fetchone()[0]
        counts=dict(self.db.execute('SELECT status,COUNT(*) FROM outcomes GROUP BY status'))
        attempts=self.db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0]
        return dict(mode=MODE, deployment_authorized=False, forecasts=total,
                    attempted=attempts, missed=attempts-total, pending=total-sum(counts.values()),
                    outcomes=counts)

    def close(self):
        if self.db is not None:
            self.db.close(); self.db=None
        if self.lock is not None:
            os.close(self.lock); self.lock=None

    def __enter__(self): return self
    def __exit__(self,*args): self.close()


@dataclass(frozen=True)
class Window:
    epoch: str
    connection: str
    asset: int
    continuity_start: float
    identity_sha256: str
    mode: str
    samples: tuple
    points: tuple

    @property
    def prices(self): return tuple(p for _,p in self.points)


class IntegratedEvidence:
    """Single event-loop owner of trace, exact sample window and journal.

    Feed may continue operating if evidence fails; this object never grants a
    gate, sends messages or decides real trades. An epoch cannot be resumed.
    """
    def __init__(self, journal, epoch, predictor=None):
        self.journal=journal; self.trace=OfflineSessionTrace(epoch)
        journal.claim_epoch(epoch)
        self.samples=deque(maxlen=1000)
        self.predictor=predictor
        require(predictor is None or isinstance(predictor,FrozenPredictor), 'pinned candidate required')
        self.failed=False
        self.last_tick=None
        self.attempted=set()

    def _break(self, reason):
        self.samples.clear(); self.last_tick=None
        self.journal.void_all(reason)

    def _fail(self):
        self.failed=True
        self.samples.clear(); self.last_tick=None
        try: self.journal.void_all('evidence_failure')
        except Exception: pass  # remaining pending are voided on reopening

    def _valid(self, now):
        old=self.trace.since
        state=self.trace.status(now)
        if state['poisoned'] or self.trace.since is None:
            if old is not None or self.samples or self.journal.pending():
                self._break('identity_unavailable')
            return False
        return not self.failed

    def ingest(self, msg):
        if self.failed: return False
        try:
            now=self.journal.now(); old=self.trace.since; conn=self.trace.connection
            if not self.trace.ingest(msg,now):
                self._fail(); return False
            if old!=self.trace.since or conn!=self.trace.connection:
                self._break('continuity_changed')
            if self.trace.since is None: return True
            if msg['kind']=='tick':
                t,p=msg['at'],msg['price']
                if self.last_tick and abs(math.log(p/self.last_tick[1]))>.001:
                    self._break('tick_jump')
                self.last_tick=(t,p)
            if msg['kind']=='sample':
                t,p=msg['at'],msg['price']
                if self.samples and not 0<t-self.samples[-1][0]<=3.5:
                    self._break('sample_gap')
                if self.trace.tick and (msg['captured_at'],p)==self.trace.tick[:2]:
                    self.samples.append((t,p))
            self.poll()
            return True
        except Exception:
            self._fail(); return False

    def poll(self):
        if self.failed: return False
        try:
            now=self.journal.now()
            if not self._valid(now): return False
            if self.samples and now-self.samples[-1][0]>3.5:
                self._break('sample_expired'); return False
            for ident,due,entry,raw in self.journal.pending():
                data=json.loads(raw); w=data['window']
                if (w['epoch']!=self.trace.epoch or w['connection']!=self.trace.connection
                    or w['continuity_start']!=self.trace.since
                    or w['identity_sha256']!=self.trace.record.evidence_sha256):
                    self._break('identity_changed'); return False
                if now>due+10:
                    self._break('settlement_late'); return False
                if now>=due+3:
                    # Wait for a sample at/after the right edge, so the nearest
                    # eligible sample cannot be displaced by later arrival.
                    if self.samples and self.samples[-1][0]>=due+3:
                        self.journal.settle(ident,due,entry,self.samples)
            return True
        except Exception:
            self._fail(); return False

    def window(self, prices, mode, history):
        """Bind exact broker-selected values to its own timestamped history and
        independent V2 accepted samples. No reconstruction from values alone."""
        if self.failed: return None
        try:
            now=self.journal.now()
            if not self._valid(now): return None
            values=vector(prices,20,20)
            history=list(history)
            require(bool(history),'missing history')
            if mode=='300s':
                recent=[(t,p) for t,p in history if history[-1][0]-t<=300]
                require(len(recent)>=240 and recent[-1][0]-recent[0][0]>=270,'short window')
                points=[recent[round(i*(len(recent)-1)/19)] for i in range(20)]
            elif mode=='latest20':
                recent=history[-20:]; points=recent
            else: return None
            require(tuple(p for _,p in points)==values,'window mismatch')
            require(len(recent)>=20 and self.trace.since<=recent[0][0] and 0<=now-recent[-1][0]<=1.5,
                    'stale or pre-identity window')
            require(all(0<b[0]-a[0]<=3.5 for a,b in zip(recent,recent[1:])), 'sample discontinuity')
            known=list(self.samples)
            require(known[-len(recent):]==recent,'unobserved sample history')
            require(self.trace.tick is not None and recent[-1][1]==self.trace.tick[1], 'entry differs from latest tick')
            return Window(self.trace.epoch,self.trace.connection,self.trace.selected,self.trace.since,
                          self.trace.record.evidence_sha256,mode,tuple(recent),tuple(points))
        except (ValueError,TypeError,IndexError,OverflowError): return None

    def _slot(self, purpose):
        now=self.journal.now(); anchor=self.journal.anchor
        slot=anchor+math.floor((now-anchor)/GRID)*GRID
        if slot<anchor or not slot<=now<=slot+1: return None
        key=(slot,purpose)
        # one attempt per purpose per slot; no retry selection after an abstention
        if key in self.attempted: return None
        self.attempted={k for k in self.attempted if k[0]==slot}; self.attempted.add(key)
        return slot if self.journal.reserve(slot,purpose) else None

    def _record(self, slot, purpose, w, f, probability, attribution, candidate=False):
        if slot is None or w is None or self.failed: return None
        require(self._valid(self.journal.now()) and w.epoch==self.trace.epoch
                and w.connection==self.trace.connection and w.continuity_start==self.trace.since
                and w.identity_sha256==self.trace.record.evidence_sha256,'identity changed before receipt')
        require(tuple(candidate_features(w.prices))==tuple(f),'feature/window mismatch')
        require(0<=probability<=1 and math.isfinite(probability),'invalid probability')
        data=dict(mode=MODE,live_binding_allowed=False,deployment_authorized=False,
                  window=asdict(w),features=f,feature_sha256=digest(f),probability=probability,
                  attribution=attribution)
        if candidate and w.mode=='300s' and self.predictor is not None:
            # Same entry, decision slot and 20 timestamped price points. Candidate
            # uses its own frozen feature implementation, not incumbent features.
            h=(slot%86400)/86400*2*math.pi
            cf=candidate_features(w.prices)+[math.sin(h),math.cos(h)]
            data['candidate']=dict(artifact=ARTIFACT,artifact_sha256=FILE_SHA,
                                  features=cf,probabilities=self.predictor.predict(cf))
        return self.journal.commit(slot,purpose,slot+HORIZON,w.prices[-1],data)

    def ensemble(self, model, features, purpose, prices, entry, history, mode):
        slot=w=f=None
        try:
            if not self.failed:
                slot=self._slot(purpose)
                if slot is not None:
                    w=self.window(prices,mode,history); f=vector(features,9,9)
        except Exception: self._fail()
        if not isinstance(model,AtomicEnsemblePreview): return model.predict(features)
        result=model.predict_attributed(features)
        try:
            if w is not None and result.generation is not None and w.prices[-1]==entry and f==vector(features,9,9):
                p=result.prediction
                self._record(slot,purpose,w,f,p.proba,dict(generation=asdict(result.generation),
                    lgb=p.lgb_proba,nn=p.nn_proba,edge=p.edge,confidence=p.confidence,direction=p.direction),
                    candidate=purpose=='execution_ensemble')
        except Exception: self._fail()
        return result.prediction

    def logistic(self, model, features, purpose, prices, entry, horizon, history, mode):
        observer=getattr(model,'_offline_logistic_observer',None)
        if not isinstance(observer,OfflineLogisticAttribution): return model.predict_proba(features)
        slot=w=None
        try:
            if not self.failed and horizon==HORIZON and purpose!='warmup_logistic':
                slot=self._slot(purpose)
                if slot is not None: w=self.window(prices,mode,history)
        except Exception: self._fail()
        count=len(observer.records)
        # Stage 4B expects no price vector for tracker calls; the integrated
        # window is captured separately from the actual learning call site.
        p=observer.predict(model,features,purpose,None if purpose=='tracker_logistic' else prices,entry,horizon)
        try:
            if w is not None and len(observer.records)==count+1 and not observer.failed and w.prices[-1]==entry:
                r=observer.records[-1]
                require(r.probability==p and r.features==vector(features,9,9),'logistic receipt mismatch')
                self._record(slot,purpose,w,r.features,p,asdict(r))
        except Exception: self._fail()
        finally:
            # Single event-loop fixture owns this observer; drain newly produced
            # records so repeated non-grid inference cannot exhaust capacity.
            del observer.records[count:]
        return p
