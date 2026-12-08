import sqlite3
import unittest
from test_paired_uncertainty import model
from local_shadow_receiver import Receiver
from live_shadow_report import report
from live_shadow_dashboard import render

class LiveReportTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.models=[model(1),model(2)]
        Receiver(self.db,self.models,[142])
        self.d=1767312000
    def add(self,offset,status="resolved",label=1):
        d=self.d+offset
        for m,p in zip(self.models,(.5,.8)):
            self.db.execute("INSERT INTO shadow_forecasts VALUES(?,?,?,?,?,?,?,?)",
                ("a",142,d,300,m["artifact_id"],p,1.08,d+.2))
        if status:
            self.db.execute("INSERT INTO shadow_outcomes VALUES(?,?,?,?,?,?,?,?,?)",
                ("a",142,d,300,d+304,d+300,1.081,label,status))
    def test_empty(self):
        p=report(self.db,self.models)["pairs"][0]
        self.assertIsNone(p["evaluation"])
        self.assertIsNone(p["descriptive_metrics"])
    def test_pairing_overlap_and_pending(self):
        self.add(0)
        self.add(60)
        self.add(600)
        self.add(1200,None)
        self.add(1800,label=None)
        p=report(self.db,self.models)["pairs"][0]
        self.assertEqual(p["counts"]["binary_outcomes"],3)
        self.assertEqual(p["counts"]["overlapping_excluded"],1)
        self.assertEqual(p["counts"]["pending"],1)
        self.assertEqual(p["counts"]["tie_or_resolved"],1)
        self.assertEqual(p["evaluation"]["paired"]["n"],2)
        self.assertEqual(p["evaluation"]["status"],"insufficient_blocks")
        self.assertAlmostEqual(p["descriptive_metrics"]["second"]["brier"],.04)
    def test_dashboard(self):
        self.add(0)
        s=render(report(self.db,self.models))
        self.assertIn("insufficient_blocks",s)
        self.assertIn("0.040000",s)
        self.assertIn("No deployment authorized",s)
    def test_read_only(self):
        self.add(0)
        self.db.execute("PRAGMA query_only=ON")
        self.assertFalse(report(self.db,self.models)["deployment_authorized"])
