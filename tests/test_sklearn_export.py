import importlib.util
import tempfile
import unittest
from pathlib import Path
from model_registry import manifest
from model_artifact import predict, save, load
from sklearn_export import export_logistic

@unittest.skipUnless(all(importlib.util.find_spec(x) is not None for x in ("numpy","pandas","sklearn")), "ML dependencies unavailable")
class ExportTests(unittest.TestCase):
    def setUp(self):
        import pandas as pd
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.linear_model import LogisticRegression
        self.x = pd.DataFrame({"momentum":[-2.,-1.,0.,1.,2.,3.],"constant":[5.]*6})
        self.model = make_pipeline(StandardScaler(),LogisticRegression(C=.1,max_iter=300))
        self.model.fit(self.x,[0,0,1,0,1,1])
        self.m = manifest(algorithm="logistic",horizon_seconds=300,features=list(self.x.columns),
                          parameters={"C":.1,"max_iter":300},training_end="2026-12-07T00:00:00Z",
                          data_sha256="a"*64,source_commit="b"*40)
    def test_export_restore_parity(self):
        artifact = export_logistic(self.model,self.m)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"model.json"
            save(path,artifact)
            restored=load(path,expected_id=artifact["artifact_id"])
            for row,p in zip(self.x.to_dict("records"),self.model.predict_proba(self.x)[:,1]):
                self.assertAlmostEqual(predict(restored,row),p,places=12)
    def test_feature_order(self):
        from model_registry import manifest
        args={k:v for k,v in self.m.items() if k not in ("model_id","schema_version")}
        args["features"]=list(reversed(args["features"]))
        with self.assertRaises(ValueError): export_logistic(self.model,manifest(**args))
    def test_parameters(self):
        args={k:v for k,v in self.m.items() if k not in ("model_id","schema_version")}
        args["parameters"]={"C":1}
        with self.assertRaises(ValueError): export_logistic(self.model,manifest(**args))
