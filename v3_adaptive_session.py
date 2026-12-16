"""Shadow-only adaptive session policy. No broker, network or order calls."""
from dataclasses import dataclass, asdict
import json
import math
import sqlite3
import os
from pathlib import Path
import stat
import fcntl
import uuid

AUDITED_SOURCE_SHA256 = "8518acecea33f16b4dea85cabc636b43985ce57dccaf737aa431ea2553bfe69f"

MODE = 'SHADOW_ADAPTIVE_SESSION_V1'

@dataclass(frozen=True)
class Policy:
    payout: float = .85
    min_n: int = 30
    window: int = 60
    max_age: int = 7*86400
    open_dwell: int = 60
    cooldown: int = 300
    max_poll_gap: int = 5
    edge: float = .035

    def __post_init__(self):
        if not (0 < self.payout <= 1 and 30 <= self.min_n <= self.window <= 1000
                and 0 < self.max_age <= 30*86400 and self.open_dwell >= 60
                and self.cooldown >= 300 and 0 < self.max_poll_gap <= 5
                and .035 <= self.edge < .5):
            raise ValueError('unsafe policy')

@dataclass(frozen=True)
class Health:
    identity_ok: bool
    tick_age: float
    sample_age: float
    model_ready: bool
    risk_ok: bool
    continuity: str
    generation: str
    observed_at: float
    source_sha256: str


def wilson(wins, n):
    if not n: return 0.
    p=wins/n; z=1.96
    return (p+z*z/(2*n)-z*math.sqrt(p*(1-p)/n+z*z/(4*n*n)))/(1+z*z/n)


def evidence(journal, now, policy, source_sha256):
    """Read a trusted integrated journal connection; only resolved execution
    forecasts on the predeclared nonoverlapping grid; no learning/fallback rows.
    Use one predeclared model implementation across prospective generations.
    """
    marker=journal.execute('SELECT mode,anchor FROM metadata').fetchall()
    if len(marker)!=1 or marker[0][0]!='OFFLINE_INTEGRATED_EVIDENCE_V1':
        raise ValueError('unexpected evidence journal')
    anchor=marker[0][1]
    rows=journal.execute('''SELECT f.slot,f.recorded,f.due,f.evidence,o.observed,o.label
        FROM forecasts f JOIN outcomes o USING(id)
        WHERE f.purpose='execution_ensemble' AND o.status='resolved'
        AND o.observed<=? AND f.slot>=? ORDER BY f.slot DESC''',(now,now-policy.max_age))
    wins=[]; last=None
    for slot,recorded,due,raw,observed,label in rows:
        if not (slot>=anchor and (slot-anchor)%660==0 and slot<=recorded<=slot+1
                and due==slot+300 and due+3<=observed<=due+10 and label in (-1,0,1)):
            raise ValueError('invalid evidence chronology')
        d=json.loads(raw); w=d['window']; a=d['attribution']; g=a['generation']
        if d['mode']!='OFFLINE_INTEGRATED_EVIDENCE_V1' or w['mode']!='300s': continue
        if g.get('source_sha256') != source_sha256: continue
        if not g.get('generation_id') or not g['published_at']<=recorded: raise ValueError('invalid generation provenance')
        p=d['probability']
        if type(p) not in (int,float) or not math.isfinite(p) or not 0<=p<=1: raise ValueError('invalid probability')
        if abs(p-.5)<policy.edge or a.get('confidence')!='High' or label==-1: continue
        if last is not None and last-slot<660: raise ValueError('overlap')
        last=slot; wins.append(int((p>.5)==bool(label)))
        if len(wins)>=policy.window: break
    return len(wins),sum(wins)

class SessionManager:
    """Single writer; atomic state/event commits. Restart never inherits OPEN.
    Call evaluate on every health observation and poll at least once per 5s.
    No live authorization, even when the shadow state is OPEN.
    """
    def __init__(self,path,now,policy=Policy()):
        self.policy=policy; self.db=None; self.lock=None; self.failed=False
        self.last=now; self.since=None; self.key=None; self.session=None
        self.state='WARMING_UP'; self.until=0.; self.reason='startup'
        path=Path(path)
        if not math.isfinite(now) or now<=0 or not path.is_absolute() or path.name!='adaptive-session.sqlite3' or path.parent.resolve()!=path.parent: raise ValueError('invalid path/time')
        st=path.parent.stat()
        if st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)!=0o700: raise ValueError('private directory required')
        try:
            self.lock=self._file(path.with_suffix('.lock')); fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            fd=self._file(path); os.close(fd)
            self.db=sqlite3.connect(path,timeout=1)
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.executescript('''CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT, policy TEXT, status TEXT, session TEXT, at REAL, until REAL, reason TEXT);
            CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at REAL, kind TEXT, session TEXT, reason TEXT);''')
            old=self.db.execute('SELECT mode,policy,status,session,at,until FROM state').fetchone()
            self.config=json.dumps(asdict(policy),sort_keys=True)
            if old:
                if old[:2]!=(MODE,self.config) or now<old[4]: raise ValueError('state/policy mismatch or clock reversal')
                self.session=old[3]; self.state=old[2]; self.until=max(old[5],now+policy.cooldown)
                self._save('COOLDOWN','restart',now)
            else: self._save('WARMING_UP','startup',now)
        except BaseException:
            self.close(); raise

    @staticmethod
    def _file(path):
        fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        s=os.fstat(fd)
        if not (stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1):
            os.close(fd); raise ValueError('unsafe state file')
        return fd

    def _save(self,state,reason,now):
        old=self.state; sid=self.session
        new=uuid.uuid4().hex if state=='OPEN' and old!='OPEN' else sid if state=='OPEN' else None
        with self.db:
            if old=='OPEN' and state!='OPEN': self.db.execute('INSERT INTO events(at,kind,session,reason) VALUES(?,?,?,?)',(now,'CLOSED',sid,reason))
            if state=='OPEN' and old!='OPEN': self.db.execute('INSERT INTO events(at,kind,session,reason) VALUES(?,?,?,?)',(now,'OPEN',new,reason))
            self.db.execute('INSERT OR REPLACE INTO state VALUES(1,?,?,?,?,?,?,?)',(MODE,self.config,state,new,now,self.until,reason))
        self.state,self.session,self.reason=state,new,reason

    def evaluate(self,now,health,journal):
        if self.failed: return self.status()
        try:
            if not math.isfinite(now) or now<self.last: raise ValueError('clock reversal')
            gap=now-self.last; self.last=now
            p=self.policy
            healthy=(health.identity_ok is True and health.model_ready is True and health.risk_ok is True
                     and bool(health.continuity) and bool(health.generation)
                     and health.source_sha256==AUDITED_SOURCE_SHA256
                     and 0<=now-health.observed_at<=p.max_poll_gap and 0<=health.tick_age<=5 and 0<=health.sample_age<=3.5)
            key=(health.continuity,health.source_sha256)
            changed=self.key is not None and key!=self.key
            self.key=key
            if gap>p.max_poll_gap or changed or not healthy:
                self.since=None
                if self.state=='OPEN': self.until=now+p.cooldown
                self._save('COOLDOWN' if now<self.until else 'UNAVAILABLE','continuity_or_health',now)
                return self.status()
            n,w=evidence(journal,now,p,health.source_sha256)
            qualified=n>=p.min_n and wilson(w,n)>=1/(1+p.payout)
            if not qualified:
                self.since=None
                if self.state=='OPEN': self.until=now+p.cooldown
                self._save('COOLDOWN' if now<self.until else 'WARMING_UP' if n<p.min_n else 'CLOSED','strict_gate',now)
            elif now<self.until:
                self.since=None; self._save('COOLDOWN','cooldown',now)
            elif self.state=='OPEN': self._save('OPEN','qualified',now)
            else:
                if self.since is None: self.since=now
                self._save('OPEN' if now-self.since>=p.open_dwell else 'CLOSED','qualified' if now-self.since>=p.open_dwell else 'opening_dwell',now)
            return self.status()|{'n':n,'wins':w,'wilson_lower':wilson(w,n),'breakeven':1/(1+p.payout)}
        except Exception:
            self.failed=True; self.since=None
            try: self.until=self.last+self.policy.cooldown; self._save('UNAVAILABLE','evidence_or_storage_failure',self.last)
            except Exception: pass
            return self.status()

    def status(self):
        return dict(mode=MODE,state='UNAVAILABLE' if self.failed else self.state,session=None if self.failed else self.session,reason='failure' if self.failed else self.reason,deployment_authorized=False,live_gate_open=False)

    def close(self):
        if self.db is not None: self.db.close(); self.db=None
        if self.lock is not None: os.close(self.lock); self.lock=None

    def poll_integrated(self, integrated, model, *, risk_ok):
        """Offline event-loop adapter for IntegratedEvidence and AtomicEnsemblePreview.
        Risk decision must be provided by the caller; never defaults to True.
        Must be invoked periodically even without market events.
        """
        try:
            ok=integrated.poll()
            now=integrated.journal.now()
            trace=integrated.trace.status(now)
            gen=model.generation
            tick=trace['last_tick_received']
            sample=integrated.samples[-1][0] if integrated.samples else None
            h=Health(bool(ok and not integrated.failed and not trace['poisoned']
                          and trace['regular_since'] is not None),
                     now-tick if tick is not None else math.inf,
                     now-sample if sample is not None else math.inf,
                     gen is not None and model.is_ready is True,risk_ok,
                     json.dumps([trace['epoch'],trace['connection'],trace['regular_since']]),
                     gen.generation_id if gen else '',now,gen.source_sha256 if gen else '')
            return self.evaluate(now,h,integrated.journal.db)
        except Exception:
            self.failed=True
            try: self._save('UNAVAILABLE','adapter_failure',self.last)
            except Exception: pass
            return self.status()
