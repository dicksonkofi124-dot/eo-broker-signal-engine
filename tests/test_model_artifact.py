import tempfile
import unittest
from pathlib import Path
from model_registry import manifest
from model_artifact import make_artifact,predict,save,load,validate
from paired_evaluation import compare

def model(coef):
    m=manifest(algorithm="logistic",horizon_seconds=300,features=["x"],parameters={"C":1},training_end="2026-12-07T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
    return make_artifact(m,coefficients=[coef],intercept=0,means=[1],scales=[2])

class ArtifactTests(unittest.TestCase):
    def test_prediction(self):
        self.assertAlmostEqual(predict(model(2),{"x":3}),.8807970779778823)
    def test_schema_mismatch(self):
        with self.assertRaises(ValueError): predict(model(2),{"y":3})
    def test_invalid_numeric(self):
        with self.assertRaises(ValueError): predict(model(2),{"x":float("nan")})
    def test_tamper(self):
        a=model(2)
        a["coefficients"]=[3]
        with self.assertRaises(ValueError): validate(a)
    def test_roundtrip(self):
        a=model(2)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"model.json"
            save(p,a)
            self.assertEqual(load(p,expected_id=a["artifact_id"]),a)
            with self.assertRaises(ValueError): load(p,expected_id="a"*64)
    def test_weights_change_identity(self):
        self.assertNotEqual(model(1)["artifact_id"],model(2)["artifact_id"])

class ComparisonTests(unittest.TestCase):
    def row(self):
        a,b=model(1),model(2)
        return a,b,{"predicted_at":"2026-12-08T00:00:00Z","resolved_at":"2026-12-08T00:05:00Z","label":1,"champion_id":a["artifact_id"],"challenger_id":b["artifact_id"],"champion_probability":.5,"challenger_probability":.8}
    def test_paired(self):
        a,b,r=self.row()
        result=compare(a,b,[r])
        self.assertLess(result["challenger_minus_champion_log_loss"],0)
        self.assertFalse(result["deployment_authorized"])
    def test_overlap(self):
        a,b,r=self.row()
        with self.assertRaises(ValueError): compare(a,b,[r,r])
    def test_attribution(self):
        a,b,r=self.row()
        r["challenger_id"]="wrong"
        with self.assertRaises(ValueError): compare(a,b,[r])
    def test_pre_cutoff(self):
        a,b,r=self.row()
        r.update(predicted_at="2026-12-07T00:00:00Z",resolved_at="2026-12-07T00:05:00Z")
        with self.assertRaises(ValueError): compare(a,b,[r])
    def test_nonfinite_probability(self):
        a,b,r=self.row()
        r["challenger_probability"]=float("nan")
        with self.assertRaises(ValueError): compare(a,b,[r])
