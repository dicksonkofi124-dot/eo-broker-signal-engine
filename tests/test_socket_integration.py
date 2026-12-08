"""Socket integration against the byte-identical production-side exporter."""
import json
import socket
import sqlite3
import tempfile
import unittest
from pathlib import Path
from local_shadow_export import Exporter
from local_shadow_receiver import Receiver
from model_registry import manifest
from model_artifact import make_artifact

class SocketIntegrationTests(unittest.TestCase):
    def test_forward_and_rotation(self):
        now=1767225600.
        clock=lambda:now
        db=sqlite3.connect(":memory:")
        m=manifest(algorithm="logistic",horizon_seconds=180,features=["f0"],parameters={},
            training_end="2025-12-31T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
        model=make_artifact(m,coefficients=[1],intercept=0,means=[0],scales=[1])
        receiver=Receiver(db,[model],[142,245],clock=clock)
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"feed.sock")
            with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
                sock.bind(path)
                sock.settimeout(1)
                exporter=Exporter(path)
                def emit(kind,price,asset=142):
                    exporter.emit(kind,now,price,asset,now)
                    self.assertTrue(receiver.ingest(sock.recv(4096)))
                try:
                    for i in range(901):
                        now=1767225600.+i
                        emit("tick",1.1+i*1e-8)
                        emit("sample",1.1+i*1e-8)
                    receiver.decide()
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM shadow_forecasts").fetchone()[0],1)
                    for i in range(1,184):
                        now=1767226500.+i
                        emit("tick",1.1001)
                        emit("sample",1.1001)
                    self.assertEqual(db.execute("SELECT label,status FROM shadow_outcomes").fetchone(),(1,"resolved"))
                    now+=1
                    emit("tick",1.1001,245)
                    self.assertEqual(receiver.asset,245)
                    self.assertIsNone(receiver.buffer.snapshot(float(int(now//60)*60)))
                    self.assertEqual(exporter.dropped,0)
                finally:
                    exporter.close()
        db.close()

    def test_missing_sample_invalidates(self):
        now=1767225600.
        db=sqlite3.connect(":memory:")
        m=manifest(algorithm="logistic",horizon_seconds=180,features=["f0"],parameters={},
            training_end="2025-12-31T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
        model=make_artifact(m,coefficients=[1],intercept=0,means=[0],scales=[1])
        r=Receiver(db,[model],[142],clock=lambda:now)
        def event(seq,kind):
            return json.dumps(dict(version=1,source="ws",epoch="a"*32,sequence=seq,
                 asset_id=142,kind=kind,timestamp=now,captured_at=now,price=1.1,dropped=0))
        r.ingest(event(1,"sample"))
        r.pending[(now,180)]=1.1
        for seq in range(2,6):
            now+=1
            r.ingest(event(seq,"tick"))
        self.assertFalse(r.ingest(event(6,"sample")))
        self.assertEqual(db.execute("SELECT status FROM shadow_outcomes").fetchone()[0],"sample_gap")
        db.close()
