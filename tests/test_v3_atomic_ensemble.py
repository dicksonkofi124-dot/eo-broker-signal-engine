import dataclasses
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from v3_atomic_ensemble import AtomicEnsemblePreview, SOURCE_SHA256, _copy_samples, load_audited_source

SOURCE = os.environ.get('EO_ENSEMBLE_AUDIT_SOURCE')


def rows(n=450, seed=42):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, 9))
    y = (x[:, 0] + .4*x[:, 2] + rng.normal(size=n) > 0).astype(int)
    return [{'features': f, 'label': label} for f, label in zip(x.tolist(), y.tolist())]


class Scaler:
    n_features_in_ = 9
    mean_ = np.zeros(9)
    var_ = scale_ = np.ones(9)

    def transform(self, x):
        return x


class Classifier:
    n_features_in_ = 9
    classes_ = np.array([0, 1])

    def __init__(self, p):
        self.p = p

    def predict_proba(self, x):
        return np.tile([1-self.p, self.p], (len(x), 1))


def complete(p=.7):
    def fit(model, data):
        model.scaler = Scaler()
        model.lgb_model = Classifier(p)
        model.nn_model = Classifier(p)
        model.last_oos_summary = 'synthetic fixture'
    return fit


class AtomicTests(unittest.TestCase):
    def setUp(self):
        if not SOURCE:
            self.fail('EO_ENSEMBLE_AUDIT_SOURCE required; no tests skipped')
        self.e = AtomicEnsemblePreview(SOURCE)
        self.data = rows()
        self.cls = self.e._legacy.DualModelEnsemble

    def fit(self, n=450, p=.7):
        with patch.object(self.cls, '_train', complete(p)):
            return self.e.maybe_retrain(rows(n))

    def test_source_guard(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)/'modified.py'
            p.write_text('raise RuntimeError("must not execute")')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                load_audited_source(p)

    def test_cold(self):
        p = self.e.predict_attributed([0.]*9)
        self.assertEqual(p.prediction.proba, .5)
        self.assertIsNone(p.generation)
        self.assertFalse(self.e.is_ready)
        self.assertEqual(self.e.train_count, 0)
        self.assertEqual(self.e.last_train_size, 0)
        self.assertEqual(self.e.last_train_time, 0.)
        self.assertIn('ready=False', self.e.status())

    def test_first_publication(self):
        self.assertTrue(self.fit())
        g = self.e.generation
        self.assertTrue(self.e.is_ready)
        self.assertEqual(g.source_sha256, SOURCE_SHA256)
        self.assertEqual(g.number, 1)
        self.assertEqual(g.sample_count, 450)
        self.assertEqual(g.training_input_sha256, _copy_samples(self.data)[1])
        self.assertEqual(self.e.predict_attributed([0.]*9).generation, g)
        self.assertAlmostEqual(self.e.predict([0.]*9).proba, .7)
        self.assertIn('trains=1, samples=450', self.e.status())
        with self.assertRaises(dataclasses.FrozenInstanceError):
            g.number = 2

    def test_noop_preserves_generation(self):
        self.assertTrue(self.fit())
        g = self.e.generation
        with patch.object(self.cls, '_train', side_effect=AssertionError('must not train')) as f:
            self.assertFalse(self.e.maybe_retrain(rows(699)))
            f.assert_not_called()
        self.assertEqual(self.e.generation, g)

    def test_too_few_rows(self):
        self.assertFalse(self.e.maybe_retrain(rows(449)))
        self.assertFalse(self.e.is_ready)

    def test_elapsed_retrain(self):
        self.assertTrue(self.fit())
        with patch('v3_atomic_ensemble.time.time', return_value=self.e.last_train_time+1200):
            self.assertTrue(self.fit(p=.2))
        self.assertEqual(self.e.train_count, 2)

    def test_generation_changes(self):
        self.assertTrue(self.fit())
        old = self.e.generation
        self.assertTrue(self.fit(700, .2))
        new = self.e.generation
        self.assertEqual(new.epoch, old.epoch)
        self.assertNotEqual(new.generation_id, old.generation_id)
        self.assertEqual(new.number, 2)
        self.assertEqual(new.sample_count, 700)
        self.assertAlmostEqual(self.e.predict([0.]*9).proba, .2)

    def test_partial_failure(self):
        self.assertTrue(self.fit())
        g = self.e.generation
        def partial(model, data):
            complete()(model, data)
            model.nn_model = None
        with patch.object(self.cls, '_train', partial):
            self.assertFalse(self.e.maybe_retrain(rows(700)))
        self.assertEqual(self.e.generation, g)
        self.assertAlmostEqual(self.e.predict([0.]*9).proba, .7)
        self.assertEqual(self.e.last_error, 'ValueError')

    def test_initial_partial_failure(self):
        def partial(model, data):
            complete()(model, data)
            model.lgb_model = None
        with patch.object(self.cls, '_train', partial):
            self.assertFalse(self.e.maybe_retrain(self.data))
        self.assertFalse(self.e.is_ready)
        self.assertIsNone(self.e.generation)

    def test_exception_retains_active(self):
        self.assertTrue(self.fit())
        old = self.e.generation
        with patch.object(self.cls, '_train', side_effect=RuntimeError('fixture sensitive details')):
            self.assertFalse(self.e.maybe_retrain(rows(700)))
        self.assertEqual(self.e.last_error, 'RuntimeError')
        self.assertEqual(self.e.generation, old)
        self.assertTrue(self.fit(700))
        self.assertIsNone(self.e.last_error)

    def test_invalid_probabilities(self):
        for p in (float('nan'), float('inf'), -0.1, 1.1):
            with self.subTest(p=p):
                self.assertFalse(self.fit(p=p))
                self.assertFalse(self.e.is_ready)

    def test_class_order(self):
        def invalid(model, data):
            complete()(model, data)
            model.nn_model.classes_ = np.array([1, 0])
        with patch.object(self.cls, '_train', invalid):
            self.assertFalse(self.e.maybe_retrain(self.data))

    def test_feature_schema(self):
        def invalid(model, data):
            complete()(model, data)
            model.scaler.n_features_in_ = 8
        with patch.object(self.cls, '_train', invalid):
            self.assertFalse(self.e.maybe_retrain(self.data))

    def test_scaler_integrity(self):
        for v in (0., -1., float('nan')):
            def invalid(model, data):
                complete()(model, data)
                model.scaler.scale_ = np.full(9, v)
            with patch.object(self.cls, '_train', invalid):
                self.assertFalse(self.e.maybe_retrain(self.data))

    def test_probability_shape(self):
        def invalid(model, data):
            complete()(model, data)
            model.nn_model.predict_proba = lambda x: np.ones((len(x), 1))
        with patch.object(self.cls, '_train', invalid):
            self.assertFalse(self.e.maybe_retrain(self.data))

    def test_probability_sum(self):
        def invalid(model, data):
            complete()(model, data)
            model.nn_model.predict_proba = lambda x: np.full((len(x), 2), .8)
        with patch.object(self.cls, '_train', invalid):
            self.assertFalse(self.e.maybe_retrain(self.data))

    def test_malformed_samples(self):
        for f, label in (([0.]*8, 1), ([False]*9, 1), ([float('nan')]*9, 1), ([0.]*9, True), ([0.]*9, 2)):
            bad = rows()
            bad[0] = {'features': f, 'label': label}
            with patch.object(self.cls, '_train') as train:
                self.assertFalse(self.e.maybe_retrain(bad))
                train.assert_not_called()

    def test_input_cap(self):
        with patch.object(self.cls, '_train') as train:
            self.assertFalse(self.e.maybe_retrain([self.data[0]]*10001))
            train.assert_not_called()

    def test_digest_order_and_label(self):
        _, digest = _copy_samples(self.data)
        self.assertNotEqual(digest, _copy_samples(self.data[::-1])[1])
        modified = rows()
        modified[0]['label'] ^= 1
        self.assertNotEqual(digest, _copy_samples(modified)[1])

    def test_copy_isolation(self):
        digest = _copy_samples(self.data)[1]
        def fit(model, data):
            original = data[0]['features'][0]
            self.data[0]['features'][0] = 99.
            self.assertEqual(data[0]['features'][0], original)
            complete()(model, data)
        with patch.object(self.cls, '_train', fit):
            self.assertTrue(self.e.maybe_retrain(self.data))
        self.assertEqual(self.e.generation.training_input_sha256, digest)

    def test_clock_reversal(self):
        self.assertTrue(self.fit())
        g = self.e.generation
        with patch('v3_atomic_ensemble.time.time', return_value=g.published_at-1):
            self.assertFalse(self.fit(700))
        self.assertEqual(self.e.generation, g)

    def test_clock_reversal_during_training(self):
        with patch.object(self.cls, '_train', complete()):
            with patch('v3_atomic_ensemble.time.time', side_effect=[100., 99.]):
                self.assertFalse(self.e.maybe_retrain(self.data))
        self.assertFalse(self.e.is_ready)

    def test_prediction_error_preserved(self):
        self.assertTrue(self.fit())
        with patch.object(self.cls, 'predict', side_effect=RuntimeError('fixture')):
            with self.assertRaisesRegex(RuntimeError, 'fixture'):
                self.e.predict([0.]*9)

    def test_training_concurrent_inference_and_writer_rejection(self):
        self.assertTrue(self.fit())
        old = self.e.generation
        entered, release = threading.Event(), threading.Event()
        results = []
        def delayed(model, data):
            model.scaler = Scaler()
            entered.set()
            if not release.wait(10):
                raise TimeoutError()
            complete(.2)(model, data)
        with patch.object(self.cls, '_train', delayed):
            t = threading.Thread(target=lambda: results.append(self.e.maybe_retrain(rows(700))))
            t.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertFalse(self.e.maybe_retrain(rows(950)))
                observed = self.e.predict_attributed([0.]*9)
                self.assertEqual(observed.generation, old)
                self.assertAlmostEqual(observed.prediction.proba, .7)
            finally:
                release.set()
                t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(results, [True])
        self.assertEqual(self.e.train_count, 2)
        self.assertAlmostEqual(self.e.predict([0.]*9).proba, .2)

    def test_inflight_prediction_pins_old_snapshot(self):
        self.assertTrue(self.fit())
        old = self.e.generation
        entered, release = threading.Event(), threading.Event()
        got = []
        # Test-only access to the old model, not an exported production API.
        model = self.e._snapshot().model
        orig = model.predict
        def delayed(f):
            entered.set()
            if not release.wait(10):
                raise TimeoutError()
            return orig(f)
        with patch.object(model, 'predict', delayed):
            t = threading.Thread(target=lambda: got.append(self.e.predict_attributed([0.]*9)))
            t.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(self.fit(700, .2))
                self.assertAlmostEqual(self.e.predict([0.]*9).proba, .2)
            finally:
                release.set()
                t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].generation, old)
        self.assertAlmostEqual(got[0].prediction.proba, .7)

    def test_epoch_distinct(self):
        self.assertTrue(self.fit())
        other = AtomicEnsemblePreview(SOURCE)
        with patch.object(other._legacy.DualModelEnsemble, '_train', complete()):
            self.assertTrue(other.maybe_retrain(self.data))
        self.assertNotEqual(other.generation.epoch, self.e.generation.epoch)


class FittedParityTests(unittest.TestCase):
    def test_two_real_generations(self):
        if not SOURCE:
            self.fail('EO_ENSEMBLE_AUDIT_SOURCE required; no tests skipped')
        e = AtomicEnsemblePreview(SOURCE)
        baseline = load_audited_source(SOURCE).DualModelEnsemble()
        probes = [r['features'] for r in rows(32, 19)]
        for n, seed in ((550, 73), (800, 74)):
            data = rows(n, seed)
            self.assertTrue(baseline.maybe_retrain(data))
            self.assertTrue(e.maybe_retrain(data), e.last_error)
            for f in probes:
                a = dataclasses.asdict(baseline.predict(f))
                b = dataclasses.asdict(e.predict_attributed(f).prediction)
                for k in ('proba', 'edge', 'lgb_proba', 'nn_proba'):
                    self.assertAlmostEqual(a.pop(k), b.pop(k), places=12)
                self.assertEqual(a, b)
            self.assertEqual(e.status(), baseline.status())
        self.assertEqual(e.train_count, 2)
        self.assertEqual(e.generation.sample_count, 800)


    def test_real_candidate_fit_keeps_active_snapshot(self):
        if not SOURCE:
            self.fail('EO_ENSEMBLE_AUDIT_SOURCE required; no tests skipped')
        e = AtomicEnsemblePreview(SOURCE)
        self.assertTrue(e.maybe_retrain(rows(450, 85)), e.last_error)
        f = rows(1, 86)[0]['features']
        before = e.predict_attributed(f)
        original = e._legacy.DualModelEnsemble._train
        entered, proceed, fitted, publish = (threading.Event() for _ in range(4))
        results = []

        def delayed_fit(candidate, data):
            entered.set()
            if not proceed.wait(30):
                raise TimeoutError('fixture start')
            original(candidate, data)
            fitted.set()
            if not publish.wait(30):
                raise TimeoutError('fixture publication')

        with patch.object(e._legacy.DualModelEnsemble, '_train', delayed_fit):
            worker = threading.Thread(target=lambda: results.append(e.maybe_retrain(rows(700, 87))))
            worker.start()
            try:
                self.assertTrue(entered.wait(10))
                proceed.set()
                # Real old-model inference while the worker owns the training slot.
                during = e.predict_attributed(f)
                self.assertEqual(during, before)
                self.assertFalse(e.maybe_retrain(rows(950)))
                self.assertTrue(fitted.wait(30))
                self.assertEqual(e.predict_attributed(f), before)
            finally:
                proceed.set()
                publish.set()
                worker.join(40)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results, [True], e.last_error)
        after = e.predict_attributed(f)
        self.assertEqual(after.generation.number, 2)
        self.assertNotEqual(after.generation, before.generation)


if __name__ == '__main__':
    unittest.main()
