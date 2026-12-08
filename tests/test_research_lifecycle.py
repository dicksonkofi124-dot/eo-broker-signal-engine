import unittest
from model_registry import manifest
from model_artifact import make_artifact
from research_lifecycle import Lifecycle

def artifact(w):
    m=manifest(algorithm="logistic",horizon_seconds=300,features=["x"],parameters={},training_end="2026-01-01T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
    return make_artifact(m,coefficients=[w],intercept=0,means=[0],scales=[1])

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.l=Lifecycle(":memory:")
        self.a,self.b=artifact(1),artifact(2)
    def tearDown(self): self.l.close()
    def select(self,a,expected=None,at="2026-01-02T00:00:00Z"):
        return self.l.select("research",a,expected=expected,at=at,reason="offline experiment")
    def test_rollback(self):
        self.select(self.a)
        self.select(self.b,self.a["artifact_id"],"2026-01-03T00:00:00Z")
        r=self.l.rollback("research",self.a,expected=self.b["artifact_id"],at="2026-01-04T00:00:00Z",reason="comparison")
        self.assertEqual(self.l.current("research"),self.a["artifact_id"])
        self.assertFalse(r["deployment_authorized"])
    def test_stale_pointer(self):
        self.select(self.a)
        with self.assertRaises(ValueError): self.select(self.b)
        self.assertEqual(self.l.current("research"),self.a["artifact_id"])
    def test_unknown_rollback(self):
        with self.assertRaises(ValueError): self.l.rollback("research",self.a,expected=None,at="2026-01-02T00:00:00Z",reason="unknown")
    def test_time_reversal(self):
        self.select(self.a)
        with self.assertRaises(ValueError): self.select(self.b,self.a["artifact_id"])
