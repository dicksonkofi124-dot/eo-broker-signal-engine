import importlib.util
import unittest
from research_dashboard import render

class DashboardTests(unittest.TestCase):
    def test_escape(self):
        s=render({"evaluation":None,"training_n":"<script>"})
        self.assertIn("&lt;script&gt;",s)
        self.assertNotIn("<script>",s)
    def test_no_evidence(self):
        self.assertIn("No paired outcomes",render({"evaluation":None}))

@unittest.skipUnless(all(importlib.util.find_spec(x) is not None for x in ("numpy","pandas","sklearn")),"ML dependencies unavailable")
class PipelineTests(unittest.TestCase):
    def test_replay(self):
        import pandas as pd
        from offline_pipeline import train_and_replay, FEATURES
        from datetime import datetime,timezone
        t=datetime(2026,12,2,tzinfo=timezone.utc).timestamp()
        data=[]
        for i in range(340):
            at=t+(i-320)*600
            data.append(dict(t=at,end=at+300,h=300,y=i%2,**{f:float(i%7+j) for j,f in enumerate(FEATURES)}))
        artifacts,report=train_and_replay(pd.DataFrame(data),300,"2026-12-02T00:00:00Z","a"*40)
        self.assertEqual(report["training_n"],320)
        self.assertEqual(report["evaluation_n"],19)
        self.assertEqual(len(artifacts),2)
        self.assertFalse(report["deployment_authorized"])
        self.assertEqual(report["evaluation"]["status"],"insufficient_blocks")
        self.assertIn("challenger",render(report))
