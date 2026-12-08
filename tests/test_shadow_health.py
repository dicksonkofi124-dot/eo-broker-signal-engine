import json
import sqlite3
import unittest
import test_local_shadow_receiver as fixtures

class HealthTests(unittest.TestCase):
    def test_health_counters(self):
        fixture=fixtures.ReceiverTests()
        fixture.setUp()
        try:
            r=fixture.r
            self.assertEqual(r.health_report()["buffer_ticks"],0)
            self.assertTrue(r.ingest(fixture.event(1)))
            fixture.now+=1
            self.assertTrue(r.ingest(fixture.event(2,kind="sample")))
            h=r.health_report()
            self.assertEqual(h["received"],2)
            self.assertEqual(h["ticks_accepted"],1)
            self.assertEqual(h["samples_accepted"],1)
            self.assertEqual(h["asset_id"],142)
            self.assertFalse(r.ingest(fixture.event(3,asset=999)))
            h=r.health_report()
            self.assertEqual(h["rejected"],1)
            self.assertEqual(h["invalid_event"],1)
            self.assertEqual(h["buffer_ticks"],0)
        finally:
            fixture.db.close()
