"""Local research selection history; never controls production."""
import sqlite3
import re
from model_artifact import validate
from model_registry import utc

class Lifecycle:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS selections(
            seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, artifact_id TEXT NOT NULL,
            selected_at TEXT NOT NULL, reason TEXT NOT NULL)""")
    def close(self):
        self.db.close()
    def current(self,scope):
        row=self.db.execute("SELECT artifact_id FROM selections WHERE scope=? ORDER BY seq DESC LIMIT 1",(scope,)).fetchone()
        return row[0] if row else None
    def select(self,scope,artifact,*,expected,at,reason):
        validate(artifact)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",scope) or not isinstance(reason,str) or not reason.strip():
            raise ValueError("Scope and reason required")
        stamp=utc(at).isoformat()
        if utc(stamp)<=utc(artifact["manifest"]["training_end"]):
            raise ValueError("Selection precedes training cutoff")
        try:
            self.db.execute("BEGIN IMMEDIATE")
            if self.current(scope)!=expected:
                raise ValueError("Selection changed")
            last=self.db.execute("SELECT selected_at FROM selections WHERE scope=? ORDER BY seq DESC LIMIT 1",(scope,)).fetchone()
            if last and utc(stamp)<=utc(last[0]):
                raise ValueError("Non-monotonic selection")
            self.db.execute("INSERT INTO selections(scope,artifact_id,selected_at,reason) VALUES(?,?,?,?)",(scope,artifact["artifact_id"],stamp,reason))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return {"research_selection":artifact["artifact_id"],"deployment_authorized":False}
    def rollback(self,scope,artifact,*,expected,at,reason):
        validate(artifact)
        if not self.db.execute("SELECT 1 FROM selections WHERE scope=? AND artifact_id=?",(scope,artifact["artifact_id"])).fetchone():
            raise ValueError("Unknown previous selection")
        return self.select(scope,artifact,expected=expected,at=at,reason="rollback: "+reason)
