import unittest
from datetime import datetime, timedelta, timezone
from model_registry import manifest
from model_artifact import make_artifact
from paired_uncertainty import uncertainty

def model(weight):
    m=manifest(algorithm="logistic",horizon_seconds=300,features=["x"],parameters={},training_end="2026-01-01T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
    return make_artifact(m,coefficients=[weight],intercept=0,means=[0],scales=[1])

def fixture(days):
    a,b=model(1),model(2)
    start=datetime(2026,1,2,tzinfo=timezone.utc)
    rows=[]
    for i in range(days):
        for minute in (0,10):
            t=start+timedelta(days=i,minutes=minute)
            rows.append({"predicted_at":t.isoformat(),"resolved_at":(t+timedelta(minutes=5)).isoformat(),
                "champion_id":a["artifact_id"],"challenger_id":b["artifact_id"],"label":i%2,
                "champion_probability":.5,"challenger_probability":.8 if i%2 else .2})
    return a,b,rows

class UncertaintyTests(unittest.TestCase):
    def test_short_history_refuses_interval(self):
        r=uncertainty(*fixture(6),repetitions=1000)
        self.assertEqual(r["status"],"insufficient_blocks")
        self.assertIsNone(r["intervals"])
    def test_paired_advantage(self):
        r=uncertainty(*fixture(24),repetitions=1000)
        self.assertLess(r["intervals"]["log_loss"]["upper"],0)
        self.assertGreater(r["intervals"]["accuracy"]["lower"],0)
        self.assertFalse(r["deployment_authorized"])
        self.assertFalse(r["independent_validation_verified"])
    def test_reproducible(self):
        args=fixture(24)
        self.assertEqual(uncertainty(*args,repetitions=1000),uncertainty(*args,repetitions=1000))
    def test_larger_blocks(self):
        r=uncertainty(*fixture(24),repetitions=1000,block_days=7)
        self.assertEqual(r["status"],"insufficient_blocks")
    def test_reject_overlap(self):
        a,b,rows=fixture(24)
        with self.assertRaises(ValueError):
            uncertainty(a,b,[rows[0],rows[0]],repetitions=1000)
    def test_bad_options(self):
        with self.assertRaises(ValueError):
            uncertainty(*fixture(24),repetitions=0)
