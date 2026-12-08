"""Generate private, atomic report snapshots from the frozen model inventory."""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from model_artifact import load
from live_shadow_report import report
from live_shadow_dashboard import render

def publish(path, content):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".snapshot-")
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    a=p.parse_args()
    root=a.root.resolve()
    os.umask(0o077)
    models=[]
    for line in (root/"frozen-models.sha256").read_text().splitlines():
        digest,rel=line.split(None,1)
        path=(root/rel.lstrip("*")).resolve()
        if root not in path.parents or not path.is_file():
            raise ValueError("Invalid inventory path")
        if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError("Frozen inventory checksum mismatch")
        if path.name!="report.json":
            models.append(load(path,expected_id=path.stem))
    if sorted(m["manifest"]["horizon_seconds"] for m in models)!=[180,180,300,300]:
        raise ValueError("Expected four frozen models")
    if len({m["artifact_id"] for m in models})!=4:
        raise ValueError("Duplicate artifacts")
    db=sqlite3.connect((root/"shadow.sqlite3").as_uri()+"?mode=ro",uri=True)
    try:
        db.execute("BEGIN")
        data=report(db,models)
    finally: db.close()
    data["generated_at"]=datetime.now(timezone.utc).isoformat()
    out=root/"dashboard"
    out.mkdir(mode=0o700,exist_ok=True)
    if out.is_symlink() or out.stat().st_mode & 0o077:
        raise ValueError("Dashboard directory must be private")
    publish(out/"latest.json",json.dumps(data,indent=2,allow_nan=False))
    publish(out/"index.html",render(data))
    print("Private report snapshot generated:",data["generated_at"])

if __name__=="__main__": main()
