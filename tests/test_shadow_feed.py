import importlib.util
import unittest

ML=all(importlib.util.find_spec(x) is not None for x in ("numpy","pandas","sklearn"))

@unittest.skipUnless(ML,"ML dependencies unavailable")
class FeedTests(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from shadow_feed import FeatureBuffer
        self.np=np
        self.start=1767225600
        self.times=np.arange(self.start,self.start+1801,5,dtype=float)
        self.prices=1.1+.0003*np.sin((self.times-self.start)/90)+.00003*np.sin((self.times-self.start)/11)
        self.buffer=FeatureBuffer("spot-eur-usd")
        self.now=self.start+1200

    def populate(self):
        for t,p in zip(self.times,self.prices):
            if t>self.now: break
            self.buffer.ingest("spot-eur-usd",float(t),float(p))

    def test_past_only(self):
        from eo_tick_research import features_at
        mask=self.times<=self.now
        a=features_at(self.times,self.prices,self.now)
        b=features_at(self.times[mask],self.prices[mask],self.now)
        self.np.testing.assert_array_equal(a[1],b[1])
        self.assertEqual(a[0],b[0])

    def test_buffer_matches_replay_features(self):
        from eo_tick_research import replay
        import pandas as pd
        self.populate()
        frame=pd.DataFrame({"t":self.times,"p":self.prices,"segment":0})
        row=replay(frame,(300,)).query("t == @self.now").iloc[0]
        _,f=self.buffer.snapshot(self.now)
        self.np.testing.assert_allclose(list(f.values()),[row[f"f{i}"] for i in range(18)],rtol=0,atol=1e-12)

    def test_stale_and_gap(self):
        self.populate()
        self.assertIsNone(self.buffer.snapshot(self.now+60))
        self.buffer.ingest("spot-eur-usd",self.now+60,1.1)
        self.assertIsNone(self.buffer.snapshot(self.now+60))

    def test_conflicting_timestamp(self):
        self.populate()
        self.assertFalse(self.buffer.ingest("spot-eur-usd",self.now,1.11))
        self.assertIsNone(self.buffer.snapshot(self.now))

    def test_wrong_asset(self):
        self.populate()
        with self.assertRaises(ValueError):
            self.buffer.ingest("other",self.now+1,1.1)
        self.assertIsNone(self.buffer.snapshot(self.now))

    def test_forecast_attribution(self):
        from model_registry import manifest
        from model_artifact import make_artifact
        self.populate()
        m=manifest(algorithm="logistic",horizon_seconds=300,features=["f0"],parameters={},
                   training_end="2025-12-31T00:00:00Z",data_sha256="a"*64,source_commit="b"*40)
        a=make_artifact(m,coefficients=[1],intercept=0,means=[0],scales=[1])
        r=self.buffer.forecast(self.now,a)
        self.assertEqual(r["artifact_id"],a["artifact_id"])
        self.assertFalse(r["deployment_authorized"])
        self.assertTrue(0<=r["probability_up"]<=1)

    def test_sampled_rule(self):
        from shadow_feed import sampled_outcome
        self.assertEqual(sampled_outcome([(99,1.09),(101,1.11)],1.1,100)["label"],1)
        self.assertEqual(sampled_outcome([(100,1.100001)],1.1,100)["label"],-1)
        self.assertIsNone(sampled_outcome([(96,1.1)],1.1,100))

    def test_raw_archive_pipeline(self):
        import gzip
        import tempfile
        from pathlib import Path
        from eo_tick_research import load_ticks,replay
        from offline_pipeline import train_and_replay
        from datetime import datetime, timezone
        cutoff=datetime(2026,12,2,tzinfo=timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"synthetic.csv.gz"
            with gzip.open(f,"wt") as out:
                out.write("ts_utc,price\n")
                for i in range(-21600,3601,5):
                    p=1.1+.0003*self.np.sin(i/90)+.00003*self.np.sin(i/11)
                    out.write(f"{cutoff+i:.3f},{p:.6f}\n")
            ticks,counts=load_ticks(d)
            data=replay(ticks,(300,))
            models,report=train_and_replay(data,300,"2026-12-02T00:00:00Z","a"*40)
            self.assertEqual(counts["clean_ticks"],5041)
            self.assertGreater(report["training_n"],300)
            self.assertGreater(report["evaluation_n"],0)
            self.assertEqual(len(models),2)
            self.assertFalse(report["deployment_authorized"])
