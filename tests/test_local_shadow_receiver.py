import json
import sqlite3
import unittest
from model_registry import manifest
from model_artifact import make_artifact
from local_shadow_receiver import Receiver

class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.now=1767225600.
        self.db=sqlite3.connect(":memory:")
        m=manifest(algorithm="logistic",horizon_seconds=180,features=["f0"],parameters={},
            training_end="2025-12-31T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
        self.model=make_artifact(m,coefficients=[1],intercept=0,means=[0],scales=[1])
        self.r=Receiver(self.db,[self.model],[142,245],clock=lambda:self.now)
    def event(self,seq,asset=142,kind="tick",price=1.1,drop=0):
        return json.dumps(dict(version=1,source="ws",epoch="a"*32,sequence=seq,
             asset_id=asset,kind=kind,timestamp=self.now,captured_at=self.now,price=price,dropped=drop))
    def test_rotation_invalidates(self):
        self.r.ingest(self.event(1))
        self.r.pending[(self.now,180)]=1.1
        self.now+=1
        self.r.ingest(self.event(2,245))
        self.assertFalse(self.r.pending)
        self.assertEqual(self.db.execute("SELECT status FROM shadow_outcomes").fetchone()[0],"stream_discontinuity")
    def test_gap_invalidates(self):
        self.r.ingest(self.event(1))
        self.r.pending[(self.now,180)]=1.1
        self.now+=1
        self.r.ingest(self.event(3,drop=1))
        self.assertFalse(self.r.pending)
    def test_unknown_asset(self):
        self.assertFalse(self.r.ingest(self.event(1,999)))
    def test_forward_record_and_resolution(self):
        start=self.now
        for i in range(901):
            self.now=start+i
            self.r.ingest(self.event(i+1,price=1.1+i*1e-8))
        self.r.decide()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM shadow_forecasts").fetchone()[0],1)
        for i in range(1,184):
            self.now=start+900+i
            self.r.ingest(self.event(901+i,kind="sample",price=1.1001))
        self.assertEqual(self.db.execute("SELECT label,status FROM shadow_outcomes").fetchone(),(1,"resolved"))
