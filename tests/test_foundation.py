import unittest
from unittest.mock import patch
from training_data import chronological_samples
from ensemble_models import DualModelEnsemble, MIN_SAMPLES_TO_TRAIN

def row(i):
    return {"id": i, "created_at": "2026-01-01T00:00:00+00:00", "features": [float(i)] * 9, "label": i % 2}

class FoundationTests(unittest.TestCase):
    def test_chronology_and_deduplication(self):
        early = dict(row(3), created_at="2025-12-31T23:59:59Z")
        self.assertEqual([x["id"] for x in chronological_samples([row(2), row(1), early, row(1)])], [3, 1, 2])

    def test_invalid_rows(self):
        self.assertEqual(chronological_samples([dict(row(1), features=[float("nan")] * 9), dict(row(2), created_at="invalid"), dict(row(3), label=2)]), [])

    def test_conflicting_duplicate(self):
        with self.assertRaises(ValueError):
            chronological_samples([row(1), dict(row(1), label=0)])

    def test_failed_candidate_keeps_snapshot(self):
        engine = DualModelEnsemble()
        samples = [row(i) for i in range(1, MIN_SAMPLES_TO_TRAIN + 1)]
        with patch.object(engine, "_train", return_value=(object(), object(), "test")):
            self.assertTrue(engine.maybe_retrain(samples))
        old = engine._snapshot
        with patch("ensemble_models.time.time", return_value=old.trained_at + 2000), patch.object(engine, "_train", return_value=(object(), None, "failed")):
            self.assertFalse(engine.maybe_retrain(samples))
        self.assertIs(engine._snapshot, old)

if __name__ == "__main__":
    unittest.main()
