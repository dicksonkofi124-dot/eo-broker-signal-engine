"""Stage 2 offline journal harness. Not a live receiver or prospective evidence.
Only use a new private research directory. No broker/network/service interface.
A binding and V3 receipt are caller assertions; this module does not authenticate them.
"""
from dataclasses import asdict
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import time
from v3_candidate_adapter import (ARTIFACT, FILE_SHA, MODELS, V3_IDS, NAMES,
                                  SEEN_THROUGH, Binding, PreviewAdapter, numeric, canonical)

MODE = 'OFFLINE_STAGE2_NOT_PROSPECTIVE'
SCHEMA = 1
INVALID = frozenset(('restart', 'stale_stream', 'stream_discontinuity',
                     'tick_discontinuity', 'sample_gap', 'invalid_event',
                     'identity_revoked', 'identity_expired', 'missing_sample',
                     'candidate_failure', 'clock_discontinuity'))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return canonical(value).decode('utf-8')


def price(value):
    return numeric(value) and 1 <= value <= 1.18


def probability(value):
    return numeric(value) and 0 <= value <= 1


class OfflineLedger:
    """Single cooperative writer, append-only decisions and terminal outcomes.
    A clock injection is for deterministic tests only. The offline marker is fixed.
    Creation and reopening are distinct operations; never adopt another database.
    """
    def __init__(self, path, anchor, *, create=False, clock=time.time):
        require(numeric(anchor) and anchor % 60 == 0 and anchor >= SEEN_THROUGH+900,
                'invalid predeclared grid')
        self.clock = clock
        self.anchor = anchor
        self.last_clock = -math.inf
        self.db = None
        self.fd = None
        now = self._now()
        path = Path(path)
        require(path.is_absolute() and path.name == 'candidate-stage2.sqlite3',
                'dedicated absolute database filename required')
        parent = path.parent.stat()
        require(parent.st_uid == os.getuid() and stat.S_IMODE(parent.st_mode) == 0o700,
                'private owner-only directory required')
        if create:
            require(now < anchor, 'grid must be declared before first decision')
            # Preserve exclusive-create semantics even if a writer is active.
            # O_EXCL below remains the authoritative race-safe check.
            if os.path.lexists(path):
                raise FileExistsError(str(path))
        # Never flock the SQLite database inode: on some platforms (including
        # macOS) that conflicts with SQLite's own byte-range locking.
        # Keep a persistent separate lock inode for cooperating ledger writers.
        lock_path = path.with_name(path.name + '.writer.lock')
        try:
            self.fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            lock_info = os.fstat(self.fd)
            require(stat.S_ISREG(lock_info.st_mode) and lock_info.st_uid == os.getuid()
                    and stat.S_IMODE(lock_info.st_mode) == 0o600 and lock_info.st_nlink == 1,
                    'private regular writer lock required')
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            flags = os.O_RDWR | os.O_NOFOLLOW
            if create:
                flags |= os.O_CREAT | os.O_EXCL
            db_fd = os.open(path, flags, 0o600)
            try:
                info = os.fstat(db_fd)
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                        'private regular database required')
            finally:
                # Close the validation descriptor before SQLite opens the file.
                os.close(db_fd)
            if not create:
                # Inspect existing DB without writing before accepting ownership.
                ro = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)
                try:
                    marker = ro.execute('SELECT mode,schema_version,anchor,artifact,artifact_sha,created FROM metadata').fetchall()
                    require(len(marker)==1 and marker[0][:5] == (MODE, SCHEMA, anchor, ARTIFACT, FILE_SHA)
                            and marker[0][5] < anchor and now >= marker[0][5], 'ledger identity mismatch')
                finally:
                    ro.close()
            self.db = sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=2)
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('PRAGMA journal_mode=DELETE')
            if create:
                self.db.executescript('''
                CREATE TABLE metadata(mode TEXT NOT NULL, schema_version INTEGER NOT NULL,
                    anchor REAL NOT NULL, artifact TEXT NOT NULL, artifact_sha TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE decisions(decision INTEGER PRIMARY KEY, epoch TEXT NOT NULL,
                    asset INTEGER NOT NULL, entry REAL NOT NULL, recorded REAL NOT NULL,
                    binding TEXT NOT NULL, preview TEXT NOT NULL, v3_refs TEXT NOT NULL);
                CREATE TABLE outcomes(decision INTEGER PRIMARY KEY REFERENCES decisions(decision),
                    status TEXT NOT NULL, observed REAL NOT NULL, sample_at REAL,
                    exit REAL, label INTEGER, receipt TEXT);
                ''')
                with self.db:
                    self.db.execute('INSERT INTO metadata VALUES(?,?,?,?,?,?)',
                                    (MODE, SCHEMA, anchor, ARTIFACT, FILE_SHA, now))
            else:
                latest = self.db.execute('SELECT MAX(t) FROM (SELECT recorded AS t FROM decisions UNION ALL SELECT observed FROM outcomes)').fetchone()[0]
                require(latest is None or now >= latest, 'clock before stored evidence')
                self.invalidate_pending('restart')
        except BaseException:
            self.close()
            raise

    def _now(self):
        now = self.clock()
        require(numeric(now) and now >= self.last_clock, 'clock discontinuity')
        self.last_clock = now
        return now

    def close(self):
        try:
            if self.db is not None:
                self.db.close()
                self.db = None
        finally:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
        # Do not unlink the lock file: another writer may have opened it.

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def record(self, adapter, decision, refs):
        """Record all five probabilities atomically; never upgrade preview provenance."""
        require(isinstance(adapter, PreviewAdapter) and adapter.anchor == self.anchor,
                'adapter grid mismatch')
        require(numeric(decision) and decision >= self.anchor and (decision-self.anchor)%660==0,
                'invalid decision grid')
        require(decision <= self._now() <= decision+2, 'late or premature recording')
        latest = self.db.execute('SELECT MAX(decision) FROM decisions').fetchone()[0]
        require(latest is None or decision > latest, 'duplicate or reversed decision')
        require(not self.db.execute('SELECT 1 FROM decisions d LEFT JOIN outcomes o USING(decision) WHERE o.decision IS NULL LIMIT 1').fetchone(),
                'previous decision still pending')
        binding = adapter.binding
        require(binding.covers(binding.epoch,binding.asset_id,decision-300,decision+310),
                'binding does not cover complete resolution interval')
        preview = adapter.preview(decision, refs)
        if preview is None:
            return False
        require(preview['mode']=='OFFLINE_PREVIEW_NOT_PROSPECTIVE' and preview['deployment_authorized'] is False
                and preview['model_id']==ARTIFACT and preview['epoch']==binding.epoch
                and preview['asset']==binding.asset_id and preview['decision']==decision and preview['horizon']==300
                and preview['identity_evidence_sha256']==binding.evidence_sha256 and price(preview['entry'])
                and set(preview['features'])==set(NAMES) and all(numeric(v) for v in preview['features'].values())
                and set(preview['probabilities'])==set(MODELS) and all(probability(v) for v in preview['probabilities'].values())
                and preview['probabilities']['neutral']==.5
                and set(preview['v3_probabilities'])==set(V3_IDS) and all(probability(v) for v in preview['v3_probabilities'].values()),
                'invalid preview')
        require(len(refs)==2 and {r['artifact'] for r in refs}==set(V3_IDS), 'missing comparison model')
        for r in refs:
            require(r['epoch']==binding.epoch and r['asset']==binding.asset_id and r['decision']==decision
                    and r['horizon']==300 and r['entry']==preview['entry']
                    and numeric(r['recorded']) and decision<=r['recorded']<=decision+1
                    and r['probability']==preview['v3_probabilities'][r['artifact']], 'V3 attribution mismatch')
        # Sample the clock after prediction computation, before the atomic insert.
        now = self._now()
        require(max(r['recorded'] for r in refs)<=now<=decision+2, 'prediction missed recording deadline')
        with self.db:
            self.db.execute('INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?)',
                            (decision,binding.epoch,binding.asset_id,preview['entry'],now,
                             encode(asdict(binding)),encode(preview),encode(refs)))
        return True

    def invalidate_pending(self, reason):
        require(reason in INVALID, 'unknown invalidation reason')
        now = self._now()
        with self.db:
            cur = self.db.execute('''INSERT INTO outcomes(decision,status,observed)
                SELECT d.decision,?,? FROM decisions d LEFT JOIN outcomes o USING(decision)
                WHERE o.decision IS NULL''', (reason,now))
        return cur.rowcount

    def resolve(self, receipt, samples, binding):
        """Verify a caller-supplied V3 receipt against the shared sampling rule.
        Caller must independently maintain feed continuity and invalidate on breaks.
        No historical receipt may be presented as live proof by this offline API.
        """
        from shadow_feed import sampled_outcome  # existing V3 rule, not a new approximation
        require(isinstance(receipt,dict) and isinstance(binding,Binding), 'receipt/binding required')
        decision = receipt['decision']
        row = self.db.execute('SELECT epoch,asset,entry,recorded,binding FROM decisions WHERE decision=?',(decision,)).fetchone()
        require(row is not None, 'unknown decision')
        require(not self.db.execute('SELECT 1 FROM outcomes WHERE decision=?',(decision,)).fetchone(), 'already terminal')
        epoch,asset,entry,recorded,original = row
        require(encode(asdict(binding))==original and receipt['epoch']==epoch and receipt['asset']==asset
                and receipt['horizon']==300, 'outcome attribution mismatch')
        now = self._now()
        due = decision+300
        observed = receipt['observed']
        require(numeric(observed) and due+3<=observed<=now<=due+10 and recorded<due-3,
                'invalid outcome chronology')
        require(binding.covers(epoch,asset,decision-300,now),'binding expired')
        require(receipt['status']=='resolved','only resolved V3 receipts accepted; invalidate explicitly otherwise')
        require(isinstance(samples,(list,tuple)) and all(numeric(t) and price(p) and t<=observed for t,p in samples),'invalid settlement samples')
        expected = sampled_outcome(samples,entry,due)
        require(expected is not None and receipt['sample_at']==expected['sample_at']
                and receipt['exit']==expected['exit_price'] and type(receipt['label']) is int
                and receipt['label']==expected['label'],'settlement mismatch')
        with self.db:
            self.db.execute('INSERT INTO outcomes VALUES(?,?,?,?,?,?,?)',
                            (decision,'resolved',now,expected['sample_at'],expected['exit_price'],expected['label'],encode(receipt)))

    def report(self):
        """Descriptive counts only; no model promotion or trading authorization."""
        counts = dict(self.db.execute('SELECT status,COUNT(*) FROM outcomes GROUP BY status'))
        total = self.db.execute('SELECT COUNT(*) FROM decisions').fetchone()[0]
        ties = self.db.execute("SELECT COUNT(*) FROM outcomes WHERE status='resolved' AND label=-1").fetchone()[0]
        return dict(mode=MODE, deployment_authorized=False, independent_identity_verified=False,
                    decisions=total, pending=total-sum(counts.values()), status=counts, ties=ties)
