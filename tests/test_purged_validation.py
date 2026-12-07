import unittest
from datetime import datetime, timedelta, timezone
from training_data import purged_train_indices, purged_cv_splits

def samples(offsets):
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [{"created_at": (base + timedelta(seconds=t)).isoformat(), "label": i % 2} for i, t in enumerate(offsets)]

class PurgeTests(unittest.TestCase):
    def test_irregular_intervals_and_boundary(self):
        rows = samples([0, 1, 89, 90, 100, 400, 400, 401])
        self.assertEqual(purged_train_indices(rows, 5, 300), [0, 1, 2])
    def test_duplicate_boundary(self):
        self.assertEqual(purged_train_indices(samples([0, 400, 400, 500]), 2, 300), [0])
    def test_unsorted_rejected(self):
        with self.assertRaises(ValueError):
            purged_train_indices(samples([100, 0, 400]), 2, 300)
    def test_each_fold_is_purged(self):
        rows = samples(range(0, 12000, 20))
        for train, val in purged_cv_splits(rows, 300):
            a = datetime.fromisoformat(rows[train[-1]]["created_at"])
            b = datetime.fromisoformat(rows[val[0]]["created_at"])
            self.assertGreater((b-a).total_seconds(), 310)
            self.assertLess(train[-1], val[0])
    def test_insufficient_temporal_coverage(self):
        with self.assertRaises(ValueError):
            list(purged_cv_splits(samples(range(100)), 300))

if __name__ == "__main__":
    unittest.main()
