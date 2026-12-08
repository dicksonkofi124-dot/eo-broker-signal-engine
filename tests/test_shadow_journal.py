import unittest
import sqlite3
from model_registry import manifest
from model_artifact import make_artifact
from shadow_journal import Journal
from paired_evaluation import compare

def model(w):
    m=manifest(algorithm="logistic",horizon_seconds=300,features=["x"],parameters={},training_end="2026-01-01T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
    return make_artifact(m,coefficients=[w],intercept=0,means=[0],scales=[1])

class JournalTests(unittest.TestCase):
    def setUp(self):
        self.j=Journal(":memory:")
        self.a,self.b=model(1),model(2)
        self.t="2026-01-02T00:00:00Z"
        self.end="2026-01-02T00:05:00Z"
    def tearDown(self): self.j.close()
    def record(self):
        for a in (self.a,self.b): self.j.record("EURUSD",self.t,1.1,a,{"x":1})
    def paired(self):
        return self.j.paired("EURUSD",300,self.a["artifact_id"],self.b["artifact_id"])
    def test_end_to_end(self):
        self.record()
        self.j.resolve("EURUSD",self.t,300,self.end,1.2)
        r=compare(self.a,self.b,self.paired()["rows"])
        self.assertLess(r["challenger_minus_champion_log_loss"],0)
    def test_duplicate(self):
        self.record()
        with self.assertRaises(sqlite3.IntegrityError): self.record()
    def test_late_forecast(self):
        self.j.record("EURUSD",self.t,1.1,self.a,{"x":1})
        self.j.resolve("EURUSD",self.t,300,self.end,1.2)
        with self.assertRaises(ValueError): self.j.record("EURUSD",self.t,1.1,self.b,{"x":1})
    def test_ties(self):
        self.record()
        self.j.resolve("EURUSD",self.t,300,self.end,1.1)
        self.assertEqual(self.paired()["ties"],1)
        self.assertEqual(self.paired()["rows"],[])
    def test_wrong_entry(self):
        self.j.record("EURUSD",self.t,1.1,self.a,{"x":1})
        with self.assertRaises(ValueError): self.j.record("EURUSD",self.t,1.2,self.b,{"x":1})
    def test_wrong_expiry(self):
        self.record()
        with self.assertRaises(ValueError): self.j.resolve("EURUSD",self.t,300,self.t,1.2)
