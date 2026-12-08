import tempfile
import sqlite3
import unittest
from pathlib import Path
from dashboard_journal import recent

class DashboardJournalTests(unittest.TestCase):
    def test_recent_readonly_join(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"test.sqlite3"
            with sqlite3.connect(p) as db:
                db.executescript("""CREATE TABLE shadow_forecasts(epoch,asset,decision,horizon,artifact,probability,entry,recorded);
                CREATE TABLE shadow_outcomes(epoch,asset,decision,horizon,status,label,exit,observed);
                INSERT INTO shadow_forecasts VALUES('a',142,100,180,'model',.6,1.08,100);
                INSERT INTO shadow_forecasts VALUES('a',142,200,180,'model',.4,1.08,200);
                INSERT INTO shadow_outcomes VALUES('a',142,100,180,'resolved',1,1.09,284);""")
            before=p.read_bytes()
            rows=recent(p)
            self.assertEqual([r["status"] for r in rows],["pending","resolved"])
            self.assertEqual(rows[1]["label"],1)
            self.assertEqual(before,p.read_bytes())
    def test_missing_database_not_created(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"missing.sqlite3"
            with self.assertRaises(sqlite3.Error): recent(p)
            self.assertFalse(p.exists())
