"""Shadow-first Telegram outbox consuming durable adaptive and evidence journals."""
from __future__ import annotations

import asyncio
import fcntl
import html
import json
import math
import os
import sqlite3
import stat
import time
import uuid
from contextlib import closing
from pathlib import Path

from v3_adaptive_session import MODE as ADAPTIVE_MODE, AUDITED_SOURCE_SHA256
from v3_integrated_evidence import MODE as EVIDENCE_MODE

DB_NAME = "notifications.sqlite3"
LOCK_NAME = "notifications.writer.lock"
STALE_AFTER = 15.0
QUEUE_LIMIT = 10000


def _directory(path):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("absolute notification directory required")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = path.lstat()
    if (path.resolve() != path or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid()
            or stat.S_IMODE(st.st_mode) != 0o700):
        raise ValueError("dedicated private notification directory required")
    return path


def _private_file(path, flags):
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    st = os.fstat(fd)
    if not (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
            and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1):
        os.close(fd)
        raise ValueError("private regular notification file required")
    return fd


def _ro(path):
    path = Path(path)
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
        raise ValueError("unsafe source journal")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)


class NotificationStore:
    """One cooperative writer with transactional signal and queue records."""
    def __init__(self, directory, clock=time.time):
        self.directory = _directory(directory)
        self.path = self.directory / DB_NAME
        self.clock = clock
        self.lock = _private_file(self.directory / LOCK_NAME, os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(self.lock)
            self.lock = None
            raise
        try:
            if not self.path.exists():
                fd = _private_file(self.path, os.O_RDWR | os.O_CREAT | os.O_EXCL)
                os.close(fd)
            else:
                fd = _private_file(self.path, os.O_RDWR)
                os.close(fd)
            self.db = sqlite3.connect(self.path, timeout=5)
            os.chmod(self.path, 0o600)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS subscribers(chat_id TEXT PRIMARY KEY,opted_in INTEGER NOT NULL,
                updated REAL NOT NULL,username TEXT);
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,opened REAL NOT NULL,closed REAL,
                close_reason TEXT,payout REAL NOT NULL,preliminary_at REAL,final_at REAL,open_reason TEXT,edge REAL NOT NULL DEFAULT 0.035);
            CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY,forecast_id TEXT NOT NULL UNIQUE,
                session_id TEXT NOT NULL REFERENCES sessions(id),created REAL NOT NULL,direction TEXT NOT NULL,
                probability REAL NOT NULL,entry REAL NOT NULL,expires REAL NOT NULL,payout REAL NOT NULL,
                outcome TEXT,exit REAL,settled REAL,delivery_state TEXT NOT NULL DEFAULT 'pending');
            CREATE TABLE IF NOT EXISTS message_map(signal_id TEXT NOT NULL REFERENCES signals(id),
                chat_id TEXT NOT NULL REFERENCES subscribers(chat_id),message_id INTEGER NOT NULL,
                PRIMARY KEY(signal_id,chat_id));
            CREATE TABLE IF NOT EXISTS queue(id INTEGER PRIMARY KEY,kind TEXT NOT NULL,key TEXT NOT NULL,
                chat_id TEXT NOT NULL REFERENCES subscribers(chat_id),body TEXT NOT NULL,reply_to INTEGER,
                signal_id TEXT,session_id TEXT,status TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,
                due REAL NOT NULL,created REAL NOT NULL,error TEXT,UNIQUE(kind,key,chat_id));
            CREATE TABLE IF NOT EXISTS summaries(session_id TEXT NOT NULL REFERENCES sessions(id),kind TEXT NOT NULL,
                created REAL NOT NULL,body TEXT NOT NULL,PRIMARY KEY(session_id,kind));
            CREATE TABLE IF NOT EXISTS rejected_forecasts(forecast_id TEXT PRIMARY KEY,reason TEXT NOT NULL,at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS research_forecasts(forecast_id TEXT PRIMARY KEY,recorded REAL NOT NULL,
                session_id TEXT,qualification TEXT NOT NULL,delivered INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS source_state(name TEXT PRIMARY KEY,status TEXT NOT NULL,observed REAL,
                detail TEXT);
            CREATE TABLE IF NOT EXISTS cursors(name TEXT PRIMARY KEY,last_id INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS source_cursors(name TEXT PRIMARY KEY,last_recorded REAL NOT NULL,last_key TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS rate_state(id INTEGER PRIMARY KEY CHECK(id=1),next_send REAL NOT NULL);
            INSERT OR IGNORE INTO rate_state VALUES(1,0);
            CREATE INDEX IF NOT EXISTS queue_due ON queue(status,due,id);
            """)
            self._migrate()
            with self.db:
                # Telegram may have accepted any interrupted send. Do not resend.
                self.db.execute("UPDATE queue SET status='uncertain',error='process stopped while sending' WHERE status='sending'")
            self.db.commit()
        except BaseException:
            if getattr(self, "db", None) is not None:
                self.db.close()
                self.db = None
            if getattr(self, "lock", None) is not None:
                os.close(self.lock)
                self.lock = None
            raise

    def _migrate(self):
        # Upgrade the first local notification database without touching source DBs.
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'signals' in tables:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(signals)")}
            additions = {
                'forecast_id': 'TEXT', 'probability': 'REAL NOT NULL DEFAULT 0.5',
                'payout': 'REAL NOT NULL DEFAULT 0.85',
                'delivery_state': "TEXT NOT NULL DEFAULT 'pending'",
            }
            for name, decl in additions.items():
                if name not in cols: self.db.execute(f"ALTER TABLE signals ADD COLUMN {name} {decl}")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS signal_forecast_id ON signals(forecast_id) WHERE forecast_id IS NOT NULL")
        if 'queue' in tables:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(queue)")}
            for name, decl in {'signal_id':'TEXT','session_id':'TEXT'}.items():
                if name not in cols: self.db.execute(f"ALTER TABLE queue ADD COLUMN {name} {decl}")
        if 'sessions' in tables:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(sessions)")}
            if 'payout' not in cols: self.db.execute("ALTER TABLE sessions ADD COLUMN payout REAL NOT NULL DEFAULT 0.85")
            if 'preliminary_at' not in cols: self.db.execute("ALTER TABLE sessions ADD COLUMN preliminary_at REAL")
            if 'final_at' not in cols: self.db.execute("ALTER TABLE sessions ADD COLUMN final_at REAL")
            if 'open_reason' not in cols: self.db.execute("ALTER TABLE sessions ADD COLUMN open_reason TEXT")
            if 'edge' not in cols: self.db.execute("ALTER TABLE sessions ADD COLUMN edge REAL NOT NULL DEFAULT 0.035")
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('schema','3')")

    def _queue(self, kind, key, chat, body, *, due=None, reply_to=None, signal_id=None, session_id=None):
        if self.db.execute("SELECT 1 FROM subscribers WHERE chat_id=? AND opted_in=1", (str(chat),)).fetchone() is None:
            return False
        now = self.clock()
        pending = self.db.execute("SELECT COUNT(*) FROM queue WHERE status='pending'").fetchone()[0]
        if pending >= QUEUE_LIMIT: raise OverflowError("notification queue capacity reached")
        self.db.execute("INSERT OR IGNORE INTO queue(kind,key,chat_id,body,reply_to,signal_id,session_id,due,created) VALUES(?,?,?,?,?,?,?,?,?)",
                        (kind, str(key), str(chat), body, reply_to, signal_id, session_id,
                         now if due is None else due, now))
        return True

    def opt_in(self, chat_id, username=None):
        with self.db:
            self.db.execute("INSERT INTO subscribers VALUES(?,1,?,?) ON CONFLICT(chat_id) DO UPDATE SET opted_in=1,updated=excluded.updated,username=excluded.username",
                            (str(chat_id), self.clock(), username))

    def import_subscriber(self, chat_id, username=None):
        with self.db: self.db.execute("INSERT OR IGNORE INTO subscribers VALUES(?,1,?,?)", (str(chat_id), self.clock(), username))

    def opt_out(self, chat_id):
        with self.db:
            self.db.execute("INSERT INTO subscribers VALUES(?,0,?,NULL) ON CONFLICT(chat_id) DO UPDATE SET opted_in=0,updated=excluded.updated", (str(chat_id),self.clock()))
            self.db.execute("UPDATE queue SET status='cancelled',error='subscriber opted out' WHERE chat_id=? AND status IN ('pending','retry')", (str(chat_id),))

    def consume_adaptive(self, path):
        """Import ordered events and state from the existing shadow SessionManager."""
        try:
            with closing(_ro(path)) as src:
                src.execute("PRAGMA query_only=ON")
                marker = src.execute("SELECT mode,policy,status,session,at,reason FROM state WHERE id=1").fetchone()
                if not marker or marker[0] != ADAPTIVE_MODE: raise ValueError("adaptive journal mode mismatch")
                policy = json.loads(marker[1]); payout = float(policy['payout']); edge=float(policy['edge'])
                if not math.isfinite(payout) or not 0 < payout <= 1: raise ValueError("invalid recorded payout")
                cursor = self.db.execute("SELECT last_id FROM cursors WHERE name='adaptive' ").fetchone()
                last_id = cursor[0] if cursor else 0
                events = src.execute("SELECT id,at,kind,session,reason FROM events WHERE id>? ORDER BY id LIMIT 1000", (last_id,)).fetchall()
                for event in events:
                    self.apply_adaptive_event(*event, payout=payout,edge=edge)
                    with self.db:
                        self.db.execute("INSERT INTO cursors VALUES('adaptive',?) ON CONFLICT(name) DO UPDATE SET last_id=excluded.last_id", (event[0],))
                with self.db:
                    self.db.execute("INSERT INTO source_state VALUES('adaptive','available',?,?) ON CONFLICT(name) DO UPDATE SET status='available',observed=excluded.observed,detail=excluded.detail",
                                    (marker[4], json.dumps({'mode':marker[0],'state':marker[2],'session':marker[3],
                                                              'at':marker[4],'reason':marker[5], 'payout':payout,'edge':edge})))
            return True
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
            self.set_source('adaptive','unavailable',type(exc).__name__)
            return False

    def apply_adaptive_event(self, event_id, at, kind, session_id, reason, *, payout,edge=.035):
        if kind not in ('OPEN','CLOSED') or not session_id or type(at) not in (int,float) or not math.isfinite(at):
            raise ValueError('invalid adaptive event')
        with self.db:
            if kind == 'OPEN':
                self.db.execute("INSERT OR IGNORE INTO sessions(id,opened,payout,open_reason,edge) VALUES(?,?,?,?,?)", (session_id,at,payout,str(reason),edge))
                if self.db.execute("SELECT 1 FROM sessions WHERE id=? AND opened=?", (session_id,at)).fetchone():
                    for chat in self._subscribers():
                        self._queue('gate_open', session_id, chat, f"🟢 <b>Adaptive shadow gate OPEN</b> · session <code>{html.escape(session_id)}</code>",due=at,session_id=session_id)
            else:
                if self.db.execute("SELECT 1 FROM sessions WHERE id=?",(session_id,)).fetchone() is None:
                    raise ValueError('CLOSED event has no preceding OPEN session')
                changed=self.db.execute("UPDATE sessions SET closed=COALESCE(closed,?),close_reason=COALESCE(close_reason,?) WHERE id=?", (at,str(reason),session_id)).rowcount
                if changed:
                    for chat in self._subscribers():
                        self._queue('gate_closed',session_id,chat,f"🔴 <b>Adaptive shadow gate CLOSED</b> · session <code>{html.escape(session_id)}</code> · {html.escape(str(reason))}",due=at,session_id=session_id)
                    self._suppress_undelivered(session_id, 'adaptive session closed')

    def opted_in(self):
        return self._subscribers()

    def _subscribers(self):
        return [r[0] for r in self.db.execute("SELECT chat_id FROM subscribers WHERE opted_in=1 ORDER BY chat_id")]

    def _summary_body(self, session_id, cutoff=None):
        s=self.db.execute("SELECT payout FROM sessions WHERE id=?", (session_id,)).fetchone()
        where="session_id=? AND delivery_state='delivered'"
        params=[session_id]
        outcome_filter=" AND outcome IS NOT NULL"
        if cutoff is not None: outcome_filter += " AND settled<=?"
        counts=dict(self.db.execute(f"SELECT outcome,COUNT(*) FROM signals WHERE {where}{outcome_filter} GROUP BY outcome",params+([cutoff] if cutoff is not None else [])))
        pending_sql=f"SELECT COUNT(*) FROM signals WHERE {where} AND (outcome IS NULL OR settled>?)" if cutoff is not None else f"SELECT COUNT(*) FROM signals WHERE {where} AND outcome IS NULL"
        pending_params=params+[cutoff] if cutoff is not None else params
        pending=self.db.execute(pending_sql,pending_params).fetchone()[0]
        delivered=self.db.execute("SELECT COUNT(*) FROM signals WHERE session_id=? AND delivery_state='delivered' AND created<=?",(session_id,cutoff if cutoff is not None else float('inf'))).fetchone()[0]
        research=self.db.execute("SELECT COUNT(*) FROM research_forecasts WHERE session_id=?",(session_id,)).fetchone()[0]
        win,loss,tie,void=(counts.get(x,0) for x in ('WIN','LOSS','TIE','VOID'))
        decided=win+loss
        wr=f"{100*win/decided:.1f}%" if decided else 'n/a'
        return_query="SELECT COALESCE(SUM(CASE outcome WHEN 'WIN' THEN payout WHEN 'LOSS' THEN -1.0 ELSE 0 END),0) FROM signals WHERE "+where+outcome_filter
        returns=self.db.execute(return_query,params+([cutoff] if cutoff is not None else [])).fetchone()[0]
        return (f"Session <code>{html.escape(session_id)}</code> · research forecasts {research} · delivered signals {delivered} · resolved {win+loss+tie+void} · pending settlements {pending}\n"
                f"WIN {win} / LOSS {loss} / TIE {tie} / VOID {void} · resolved win rate {wr}\n"
                f"Modeled paper return {returns:+.2f}u (payout {s[0]:.2f}; not actual trading profit)")

    def _summary(self, session_id, kind, at):
        row=self.db.execute("SELECT 1 FROM summaries WHERE session_id=? AND kind=?",(session_id,kind)).fetchone()
        if row: return
        body=f"📊 <b>{'Preliminary' if kind=='preliminary' else 'Final'} session summary</b>\n"+self._summary_body(session_id,at if kind=='preliminary' else None)
        self.db.execute("INSERT INTO summaries VALUES(?,?,?,?)",(session_id,kind,at,body))
        for chat in self._subscribers(): self._queue('summary_'+kind,session_id,chat,body,due=at,session_id=session_id)
        col='preliminary_at' if kind=='preliminary' else 'final_at'
        self.db.execute(f"UPDATE sessions SET {col}=? WHERE id=?",(at,session_id))

    def _finalize(self, session_id, at):
        pending=self.db.execute("SELECT COUNT(*) FROM signals WHERE session_id=? AND delivery_state='delivered' AND outcome IS NULL",(session_id,)).fetchone()[0]
        if pending==0 and self.db.execute("SELECT closed FROM sessions WHERE id=?",(session_id,)).fetchone()[0] is not None:
            self._summary(session_id,'final',at)

    def _suppress_undelivered(self, session_id, reason):
        with self.db:
            self.db.execute("UPDATE queue SET status='suppressed',error=? WHERE session_id=? AND kind='signal' AND status IN ('pending','retry')",(reason,session_id))
            self.db.execute("UPDATE signals SET delivery_state='suppressed' WHERE session_id=? AND delivery_state='pending'",(session_id,))

    def _session_for(self, recorded):
        return self.db.execute("SELECT id,payout,closed,final_at,open_reason,edge FROM sessions WHERE opened<=? AND (closed IS NULL OR closed>?) ORDER BY opened DESC LIMIT 1",(recorded,recorded)).fetchone()

    def register_forecast(self, forecast_id, recorded, due, entry, evidence, *, slot=None, now=None):
        """Atomically attribute one integrated execution forecast and queue its shadow signal."""
        now=self.clock() if now is None else now
        data=json.loads(evidence) if isinstance(evidence,str) else evidence
        probability=data.get('probability')
        try:
            window=data['window']; attribution=data['attribution']; generation=attribution['generation']
            valid=(data.get('mode')==EVIDENCE_MODE and window.get('mode')=='300s'
                   and type(slot) is int and slot<=recorded<=slot+1
                   and due==slot+300 and generation.get('generation_id')
                   and generation.get('source_sha256')==AUDITED_SOURCE_SHA256
                   and type(generation.get('published_at')) in (int,float)
                   and generation['published_at']<=recorded and attribution.get('confidence')=='High'
                   and type(probability) in (int,float) and math.isfinite(probability)
                   and 0<=probability<=1)
        except (KeyError,TypeError,AttributeError): valid=False
        session=self._session_for(recorded)
        if not valid or session is None or abs(probability-.5)<(session['edge'] if session else .035):
            self._record_research(forecast_id,recorded,session['id'] if session else None,'unqualified evidence or weak edge')
            return None
        if (session is None or (session['closed'] is not None and recorded >= session['closed']) or session['final_at'] is not None
                or session['open_reason']!='qualified'):
            self._record_research(forecast_id,recorded,session['id'] if session else None,'adaptive/risk qualification unavailable')
            return None
        risk=data.get('risk_qualification')
        if not (isinstance(risk,dict) and risk.get('approved') is True
                and risk.get('forecast_id')==str(forecast_id)
                and risk.get('session_id')==session['id']
                and type(risk.get('recorded')) in (int,float)
                and math.isfinite(risk['recorded']) and risk['recorded']<=recorded):
            self._record_research(forecast_id,recorded,session['id'],'durable per-signal risk approval unavailable')
            return None
        direction='BUY' if probability > .5 else 'SELL' if probability < .5 else 'TIE'
        signal_id=f"sig-{forecast_id}"
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO signals(id,forecast_id,session_id,created,direction,probability,entry,expires,payout) VALUES(?,?,?,?,?,?,?,?,?)",
                            (signal_id,forecast_id,session['id'],recorded,direction,probability,float(entry),due,session['payout']))
            if direction != 'TIE' and due > now and session['closed'] is None:
                body=(f"<b>{direction} · Adaptive shadow signal</b> · <code>{html.escape(signal_id)}</code>\n"
                      f"Session <code>{html.escape(session['id'])}</code> · entry <code>{entry:.5f}</code> · expires {int(due-recorded)}s")
                for chat in self._subscribers():
                    self._queue('signal',signal_id,chat,body,due=recorded,signal_id=signal_id,session_id=session['id'])
            elif session['closed'] is not None:
                self.db.execute("UPDATE signals SET delivery_state='suppressed' WHERE id=?",(signal_id,))
            elif due <= now:
                self.db.execute("UPDATE signals SET delivery_state='stale' WHERE id=?",(signal_id,))
        return signal_id

    def _record_research(self,forecast_id,recorded,session_id,qualification):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO research_forecasts(forecast_id,recorded,session_id,qualification) VALUES(?,?,?,?)",
                            (str(forecast_id),recorded,session_id,qualification))

    def _adaptive_open(self):
        row=self.db.execute("SELECT status,observed,detail FROM source_state WHERE name='adaptive'").fetchone()
        if not row or row['status']!='available' or row['observed'] is None or self.clock()-row['observed']>STALE_AFTER:
            return None
        try: detail=json.loads(row['detail'] or '{}')
        except (ValueError,TypeError): return None
        if detail.get('state')!='OPEN' or detail.get('reason')!='qualified': return None
        return detail

    def reject_forecast(self, forecast_id, reason):
        with self.db: self.db.execute("INSERT OR IGNORE INTO rejected_forecasts VALUES(?,?,?)",(str(forecast_id),reason,self.clock()))

    def settle_forecast(self, forecast_id, status, label=None, exit_price=None, observed=None):
        row=self.db.execute("SELECT id,session_id,probability FROM signals WHERE forecast_id=?",(str(forecast_id),)).fetchone()
        if row is None: return False
        if not str(status).startswith('resolved'):
            outcome='VOID'
        elif label == -1 or row['probability']==.5:
            outcome='TIE'
        elif label in (0,1):
            outcome='WIN' if ((row['probability']>.5)==bool(label)) else 'LOSS'
        else:
            outcome='VOID'
        at=self.clock() if observed is None else observed
        with self.db:
            changed=self.db.execute("UPDATE signals SET outcome=?,exit=?,settled=? WHERE id=? AND outcome IS NULL",(outcome,exit_price,at,row['id'])).rowcount
            if not changed: return False
            maps=self.db.execute("SELECT m.chat_id,m.message_id FROM message_map m JOIN subscribers s USING(chat_id) WHERE m.signal_id=? AND s.opted_in=1",(row['id'],)).fetchall()
            text=f"{ {'WIN':'✅','LOSS':'❌','TIE':'➖','VOID':'⚪'}[outcome] } <b>{outcome}</b> · signal <code>{html.escape(row['id'])}</code> · session <code>{html.escape(row['session_id'])}</code>"
            if exit_price is not None: text+=f"\nExit <code>{float(exit_price):.5f}</code>"
            for m in maps: self._queue('outcome',row['id'],m['chat_id'],text,due=at,reply_to=m['message_id'],signal_id=row['id'],session_id=row['session_id'])
            # A delivered original without a durable map is never replied to unthreaded.
            delivered=self.db.execute("SELECT COUNT(*) FROM queue WHERE kind='signal' AND key=? AND status='sent'",(row['id'],)).fetchone()[0]
            if delivered and not maps:
                self.db.execute("INSERT OR IGNORE INTO queue(kind,key,chat_id,body,reply_to,signal_id,session_id,status,due,created,error) "
                                "SELECT 'outcome',?,chat_id,?,NULL,?,?, 'failed',?,?,'original message mapping unavailable' FROM subscribers WHERE opted_in=1",
                                (row['id'],text,row['id'],row['session_id'],at,at))
        return True

    def reconcile_evidence(self, path, *, now=None, limit=10000):
        """Idempotently import forecasts and replay durable outcomes after crashes."""
        now=self.clock() if now is None else now
        try:
            with closing(_ro(path)) as src:
                src.execute("PRAGMA query_only=ON")
                marker=src.execute("SELECT mode FROM metadata").fetchall()
                if len(marker)!=1 or marker[0][0]!=EVIDENCE_MODE: raise ValueError('evidence journal mode mismatch')
                cursor=self.db.execute("SELECT last_recorded,last_key FROM source_cursors WHERE name='evidence' ").fetchone()
                if cursor:
                    rows=src.execute("SELECT id,purpose,slot,recorded,due,entry,evidence FROM forecasts WHERE purpose='execution_ensemble' AND (recorded>? OR (recorded=? AND id>?)) ORDER BY recorded,id LIMIT ?",(cursor[0],cursor[0],cursor[1],limit)).fetchall()
                else:
                    rows=src.execute("SELECT id,purpose,slot,recorded,due,entry,evidence FROM forecasts WHERE purpose='execution_ensemble' ORDER BY recorded,id LIMIT ?",(limit,)).fetchall()
                for ident,purpose,slot,recorded,due,entry,evidence in rows:
                    self.register_forecast(ident,recorded,due,entry,evidence,slot=slot,now=now)
                    with self.db:
                        self.db.execute("INSERT INTO source_cursors VALUES('evidence',?,?) ON CONFLICT(name) DO UPDATE SET last_recorded=excluded.last_recorded,last_key=excluded.last_key",(recorded,ident))
                pending_ids=[r[0] for r in self.db.execute("SELECT forecast_id FROM signals WHERE outcome IS NULL ORDER BY created LIMIT ?",(min(limit,1000),)).fetchall()]
                outcomes=[]
                for offset in range(0,len(pending_ids),400):
                    chunk=pending_ids[offset:offset+400]
                    marks=','.join('?' for _ in chunk)
                    outcomes.extend(src.execute(f"SELECT id,status,label,exit_price,observed FROM outcomes WHERE id IN ({marks}) ORDER BY observed",chunk).fetchall())
                for ident,status,label,exit_price,observed in outcomes:
                    self.settle_forecast(ident,status,label,exit_price,observed)
                scan_complete=len(rows)<limit
                if scan_complete:
                    for sid,closed,preliminary in self.db.execute("SELECT id,closed,preliminary_at FROM sessions WHERE closed IS NOT NULL").fetchall():
                        if preliminary is None: self._summary(sid,'preliminary',closed)
                        self._finalize(sid,now)
                latest=src.execute("SELECT MAX(t) FROM (SELECT created AS t FROM metadata UNION ALL SELECT recorded FROM forecasts UNION ALL SELECT observed FROM outcomes)").fetchone()[0]
            self.set_source('evidence','available' if scan_complete else 'syncing',json.dumps({'scan_complete':scan_complete,'processed':len(rows)}),observed=latest)
            return True
        except (OSError,sqlite3.Error,ValueError,TypeError) as exc:
            self.set_source('evidence','unavailable',type(exc).__name__)
            return False

    def set_source(self,name,status,detail,*,observed=None):
        with self.db: self.db.execute("INSERT INTO source_state VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET status=excluded.status,observed=excluded.observed,detail=excluded.detail",(name,status,self.clock() if observed is None else observed,detail))

    def eligible(self, item):
        if not self.db.execute("SELECT 1 FROM subscribers WHERE chat_id=? AND opted_in=1",(item['chat_id'],)).fetchone(): return False,'subscriber opted out'
        if item['kind']=='signal':
            row=self.db.execute("SELECT s.expires,se.closed,se.final_at FROM signals s JOIN sessions se ON se.id=s.session_id WHERE s.id=?",(item['key'],)).fetchone()
            if not row: return False,'signal attribution unavailable'
            if row['expires'] <= self.clock(): return False,'signal expired'
            if row['closed'] is not None or row['final_at'] is not None: return False,'adaptive session closed'
            active=self._adaptive_open()
            signal_session=self.db.execute("SELECT session_id FROM signals WHERE id=?",(item['key'],)).fetchone()[0]
            if not active or active.get('session')!=signal_session: return False,'adaptive source unavailable or stale'
        if item['kind']=='gate_open':
            row=self.db.execute("SELECT closed,final_at FROM sessions WHERE id=?",(item['key'],)).fetchone()
            if not row or row['closed'] is not None or row['final_at'] is not None: return False,'adaptive session closed'
            active=self._adaptive_open()
            if not active or active.get('session')!=item['key']: return False,'adaptive source unavailable or stale'
        if item['reply_to'] is not None and (type(item['reply_to']) is not int or item['reply_to'] <= 0): return False,'invalid reply target'
        return True,''

    def claim(self):
        now=self.clock()
        with self.db:
            if self.db.execute("SELECT next_send FROM rate_state WHERE id=1").fetchone()[0] > now: return None
            rows=self.db.execute("SELECT * FROM queue WHERE status IN ('pending','retry') AND due<=? ORDER BY id LIMIT 100",(now,)).fetchall()
            for item in rows:
                good,reason=self.eligible(item)
                if not good:
                    status='cancelled' if reason=='subscriber opted out' else 'suppressed'
                    self.db.execute("UPDATE queue SET status=?,error=? WHERE id=?",(status,reason,item['id']))
                    if item['kind']=='signal': self.db.execute("UPDATE signals SET delivery_state=? WHERE id=? AND delivery_state!='delivered'",(status,item['key']))
                    continue
                self.db.execute("UPDATE queue SET status='sending',attempts=attempts+1 WHERE id=?",(item['id'],))
                return self.db.execute("SELECT * FROM queue WHERE id=?",(item['id'],)).fetchone()
        return None

    def complete(self,item,message_id,chat_id):
        if type(message_id) is not int or message_id <= 0 or str(chat_id) != str(item['chat_id']):
            self.quarantine(item['id'],'invalid Telegram message/chat identifiers')
            return False
        with self.db:
            self.db.execute("UPDATE queue SET status='sent',error=NULL WHERE id=? AND status='sending'",(item['id'],))
            self.db.execute("UPDATE rate_state SET next_send=? WHERE id=1",(self.clock()+1.05,))
            if item['kind']=='signal':
                self.db.execute("INSERT OR IGNORE INTO message_map VALUES(?,?,?)",(item['key'],item['chat_id'],message_id))
                self.db.execute("UPDATE signals SET delivery_state='delivered' WHERE id=?",(item['key'],))
                self.db.execute("UPDATE research_forecasts SET delivered=1 WHERE forecast_id=(SELECT forecast_id FROM signals WHERE id=?)",(item['key'],))
                outcome=self.db.execute("SELECT outcome,exit,session_id FROM signals WHERE id=?",(item['key'],)).fetchone()
                if outcome and outcome['outcome']:
                    body=self._outcome_body(item['key'],outcome['outcome'],outcome['exit'],outcome['session_id'])
                    self._queue('outcome',item['key'],item['chat_id'],body,due=self.clock(),reply_to=message_id,signal_id=item['key'],session_id=outcome['session_id'])
        return True

    def _outcome_body(self,signal_id,outcome,exit_price,session_id):
        body=f"{ {'WIN':'✅','LOSS':'❌','TIE':'➖','VOID':'⚪'}[outcome] } <b>{outcome}</b> · signal <code>{html.escape(signal_id)}</code> · session <code>{html.escape(session_id)}</code>"
        return body+(f"\nExit <code>{float(exit_price):.5f}</code>" if exit_price is not None else '')

    def retry(self,item_id,delay,error):
        with self.db:
            self.db.execute("UPDATE queue SET status='retry',due=?,error=? WHERE id=? AND status='sending'",(self.clock()+max(1,delay),str(error)[:120],item_id))
            self.db.execute("UPDATE rate_state SET next_send=MAX(next_send,?) WHERE id=1",(self.clock()+max(1,delay),))

    def fail(self,item_id,error,status='failed'):
        with self.db: self.db.execute("UPDATE queue SET status=?,error=? WHERE id=? AND status='sending'",(status,str(error)[:120],item_id))

    def quarantine(self,item_id,error): self.fail(item_id,error,'uncertain')

    def next(self,now=None):
        now=self.clock() if now is None else now
        return self.db.execute("SELECT * FROM queue WHERE status IN ('pending','retry') AND due<=? ORDER BY id LIMIT 1",(now,)).fetchone()

    def health(self):
        counts=dict(self.db.execute("SELECT status,COUNT(*) FROM queue GROUP BY status"))
        return {'queue':counts,'uncertain':counts.get('uncertain',0),'pending':counts.get('pending',0)+counts.get('retry',0),
                'sent':counts.get('sent',0),'subscribers':self.db.execute("SELECT COUNT(*) FROM subscribers WHERE opted_in=1").fetchone()[0],
                'pending_settlements':self.db.execute("SELECT COUNT(*) FROM signals WHERE outcome IS NULL").fetchone()[0]}

    def close(self):
        if getattr(self,'db',None): self.db.close(); self.db=None
        if getattr(self,'lock',None) is not None: os.close(self.lock); self.lock=None


async def dispatch_one(store, client, token):
    """One delivery attempt; only definite non-deliveries are retried."""
    item=store.claim()
    if item is None:return False
    payload={'chat_id':item['chat_id'],'text':item['body'],'parse_mode':'HTML'}
    if item['reply_to'] is not None:
        payload['reply_parameters']={'message_id':item['reply_to'],'allow_sending_without_reply':False}
    try:
        response=await client.post(f"https://api.telegram.org/bot{token}/sendMessage",json=payload)
        data=response.json()
        if response.status_code==429:
            wait=max(1,int((data.get('parameters') or {}).get('retry_after',5)))
            store.retry(item['id'],wait,'Telegram rate limit');return True
        if response.status_code==403:
            store.opt_out(item['chat_id']);store.fail(item['id'],'Telegram denied subscriber');return True
        if response.status_code==400:
            store.fail(item['id'],'Telegram rejected request or original reply is unavailable');return True
        if response.status_code>=500 or not data.get('ok'):
            store.quarantine(item['id'],f"ambiguous Telegram response ({response.status_code})");return True
        result=data.get('result') or {}; chat=result.get('chat') or {}
        store.complete(item,result.get('message_id'),chat.get('id'))
    except asyncio.CancelledError:
        store.quarantine(item['id'],'worker cancelled during send');raise
    except Exception as exc:
        name=type(exc).__name__
        if name in ('ConnectError','ConnectTimeout') and item['attempts']<8:
            store.retry(item['id'],min(300,2**min(item['attempts'],8)),f"connection failure {name}")
        else: store.quarantine(item['id'],f"ambiguous {name}")
    return True


async def notification_worker(store, token, *, enabled=False, stop_event=None, interval=.2, client_factory=None):
    """Bounded single-worker dispatcher, isolated from market and prediction loops."""
    stop_event=stop_event or asyncio.Event()
    if not enabled:
        await stop_event.wait()
        return
    import httpx
    client_factory=client_factory or (lambda: httpx.AsyncClient(timeout=12))
    async with client_factory() as client:
        while not stop_event.is_set():
            try:
                did=await dispatch_one(store,client,token)
            except asyncio.CancelledError:
                raise
            if not did:
                try: await asyncio.wait_for(stop_event.wait(),timeout=interval)
                except asyncio.TimeoutError: pass
