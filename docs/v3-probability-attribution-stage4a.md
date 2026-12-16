# Stage 4A — offline incumbent ensemble probability attribution

Offline research only. No live binding, deployment, signal publishing or trading
authorization. Starting research commit: `564fd1cb74d0358acf1a2ca6dab2cb91181c591f`.

## Scope and source audit

The exact owner-supplied broker snapshot is pinned to SHA256
`31e9c418b19e5440f805614e021f543a715351956887a720ad7fe4295360d5e1`.
The incumbent ensemble implementation was reviewed at production Git revision
`9756e2ee5139ddb114eb1578e2463eb510737ae3` (`ensemble_models.py`).
The previously audited source checksum is recorded as a reference in the module;
this package does not load the real ensemble source or hash fitted model state.

The existing broker calls ensemble.predict in two paths: execution_loop and
_ens_add_sample. The former sets last_ai_output only after possible asynchronous
risk-filter checks, so the later status timestamp is not inference time. The
latter receives features and a price but not the original timestamped window.
Retraining runs via asyncio.to_thread and the incumbent training method mutates
scaler and model references before updating train_count. A train counter by
itself cannot establish which model produced a probability.

## Preview behavior

The checksum-pinned source transformation replaces exactly the two prediction
calls and the worker retrain dispatch with wrappers. The complete source is
syntax-checked in memory; selected methods are compiled in an offline fixture
namespace. The broker module is never imported. No provider, browser, database,
real model fitting, external network, Telegram or production file writes occur.
The synthetic model returns a fixture prediction, and wrappers preserve that
object and call the original fixture method once. There is no automatic
activation or environment switch. The preview is not combined with Stage 3F's
lifecycle transform; composing and validating these changes is a later task.

Attribution requires an observed successful retrain of the same model object
with both model components and scaler present. A short metadata lock protects
revision and active-training counters but does not cover inference or training.
Any training attempt invalidates existing attribution; a successful observed
completion establishes a new process-local generation. No-op and unsuccessful
training also invalidate it, conservatively. An overlapping train invalidates
the affected inference; concurrent training attempts disable the collector.
Observed object replacement, invalid numeric data, clock discontinuity and full
bounded fixture storage reject attribution. This does not stop or correct races
in the incumbent model itself. Original prediction exceptions remain exceptions.
The collector is a controlled test object, not a production fault-isolation API.

Each immutable receipt includes a UUID, process-local epoch/generation, observed
training count, local start/completion timestamps, exact nine-element input
vector and length-prefixed binary64 SHA256, returned ensemble and component
probabilities, direction, confidence, entry and configured 300s horizon. For
execution only, the price-vector digest identifies the exact values handed to
feature extraction, not their timestamps or provenance. Learning receipts
explicitly lack that digest. No identity binding is asserted, no expiry is
settled, and no durable or prospective evidence is claimed. Default capacity
4096 is a synthetic memory bound, not a proposed production retention policy.

## Validation

```
EO_BROKER_AUDIT_SOURCE=/absolute/path/to/audited/broker.py \
python -m unittest discover -s tests -p 'test_v3_probability_attribution.py' -v
```

31 dedicated tests include actual extracted execution, learning and worker
retraining call sites with synthetic models, pre-filter-await timing, return
parity, source hash guard, AST checks on other broker methods, overlapping
worker training and rejection paths. Combined Stage 3B–4A suite: 177 tests.
Mac complete regression target: 305 (274 + 31). Actual fitted-model parity,
real Playwright, runtime model fingerprinting and native ARM64 remain untested.

## Remaining gates

Capture online logistic fallback separately at its actual predict_proba calls;
verify all model mutation paths and exact fitted-state lineage; make training
publication atomic or establish equivalent reliable attribution; distinguish
rolling 300s input from latest-20 fallback and bind timestamped samples; merge
with lifecycle and receiver evidence; establish durable pre-outcome receipt
and continuous settlement identity; test abrupt restart, replay and clocks;
then evaluate the adaptive session policy in shadow. No changes to strict gate,
allowed hours, models, V1 telemetry, existing datasets or either scheduled
restart. Telegram-only OPEN/CLOSED notifications and threaded paper outcomes
remain approved future requirements, not implemented by Stage 4A.
