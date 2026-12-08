import unittest
from unittest.mock import patch
from types import SimpleNamespace
from dashboard_health import snapshot, UNITS

class HealthSnapshotTests(unittest.TestCase):
    @patch("dashboard_health.subprocess.run")
    def test_whitelisted_units(self,run):
        run.return_value=SimpleNamespace(stdout="active\n")
        data=snapshot()
        self.assertEqual(set(data["services"]),set(UNITS))
        self.assertTrue(all(s=="active" for s in data["services"].values()))
        self.assertEqual(run.call_count,4)
        self.assertGreater(data["memory_total"],0)
        self.assertGreaterEqual(data["cpu_total"],data["cpu_idle"])
    @patch("dashboard_health.subprocess.run",side_effect=OSError)
    def test_service_unavailable(self,run):
        self.assertTrue(all(s=="unknown" for s in snapshot()["services"].values()))
