import tempfile
import unittest
from model_registry import manifest, Registry
from promotion_review import promotion_review

def candidate():
    return manifest(algorithm="logistic", horizon_seconds=300, features=["momentum"],
                    parameters={"C": 0.1}, training_end="2026-12-07T18:00:00Z",
                    data_sha256="a"*64, source_commit="b"*40)

class RegistryTests(unittest.TestCase):
    def test_deterministic_id(self):
        self.assertEqual(candidate(), candidate())
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Registry(directory)
            record = candidate()
            self.assertEqual(store.save(record), store.save(record))
            self.assertEqual(store.load(record["model_id"]), record)
    def test_tamper_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Registry(directory)
            record = candidate()
            path = store.save(record)
            path.write_text(path.read_text().replace("logistic", "changed"))
            with self.assertRaises(ValueError):
                store.load(record["model_id"])
    def test_path_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                Registry(directory).load("../secret")
    def test_missing_evidence_fails_closed(self):
        report = promotion_review(candidate(), {})
        self.assertFalse(report["ready_for_manual_review"])
        self.assertFalse(report["deployment_authorized"])
    def test_overlapping_holdout(self):
        report = promotion_review(candidate(), {"holdout_start":"2026-12-07T18:00:00Z",
                                                 "holdout_end":"2026-12-08T00:00:00Z"})
        self.assertIn("holdout_overlaps_training", report["blockers"])
    def test_review_never_authorizes_deployment(self):
        record = candidate()
        evidence = dict.fromkeys(("protocol_frozen_before_holdout", "independent_review",
            "paired_baselines_verified", "dependence_aware_uncertainty_verified",
            "data_integrity_verified", "integration_tests_passed"), True)
        evidence.update(model_id=record["model_id"], holdout_start="2026-12-08T00:00:00Z",
                        holdout_end="2026-12-09T00:00:00Z")
        report = promotion_review(record, evidence)
        self.assertTrue(report["ready_for_manual_review"])
        self.assertFalse(report["deployment_authorized"])
        self.assertFalse(report["live_execution_authorized"])

if __name__ == "__main__":
    unittest.main()
