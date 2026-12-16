# Stage 4C — offline atomic ensemble publication

Offline research only. Starting research commit:
`ef0eb83dc392b3ed610917df22aeba6482e42bbb`. Not a production patch,
model promotion, live integration, deployment or trading authorization.

## Source and ownership

Supply the exact audited private `ensemble_models.py` from production revision
`9756e2ee5139ddb114eb1578e2463eb510737ae3`, SHA256
`8518acecea33f16b4dea85cabc636b43985ce57dccaf737aa431ea2553bfe69f`.
The preview verifies bytes before executing this trusted source in a separate
module namespace. This is a source integrity guard, not a sandbox for arbitrary
code. The original source is not included. Only synthetic data are used in
these tests. No broker module, account, provider, production model file,
credentials, database, network or Telegram integration is required.

## Publication contract

A nonblocking writer lock permits one retrain at a time. A fresh audited
ensemble object fits the copied candidate rows with the original `_train`
implementation, including its current preprocessing, calibration, weights,
parameters and training order. The active object is not trained or modified.
After candidate validation the writer swaps a single snapshot reference under
a short state lock. Readers pin one reference, then run original `predict`
under that snapshot's inference lock. Readers already holding an old snapshot
can finish after publication. No lock covering training also covers inference.

`predict_attributed` returns the exact original prediction object plus a frozen
process-local generation descriptor. The descriptor includes epoch, ordinal,
UUID, source checksum, supplied training-input checksum, row count and local
publication time. It is not a fitted-estimator hash, authentic historical
lineage, or durable prediction receipt. The ordinary `predict` returns only
the original prediction. Cold-start predictions have no generation. Estimator
references are kept private by convention, not made cryptographically immutable.
Arbitrary external mutation, runtime code replacement and process crash
persistence are outside this prototype's contract.

Validation requires both calibrated estimators and scaler, nine input features,
class order [0, 1], finite scaler state and positive scale, and valid probability
shape/range/sum on four smoke probes. Original ensemble probability and edge
consistency are checked. These smoke probes are not out-of-sample performance
validation. Failure leaves the last complete generation active; failed initial
training remains cold. No-op retraining leaves state unchanged. This deliberately
differs from the incumbent's acceptance of a single surviving model. Input
validation also rejects malformed/nonfinite rows rather than silently filtering
or coercing them. The experimental input cap is 10,000 rows. Neither rule is a
production policy change. Existing 450-row minimum, 250-row increment and
1200-second interval are retained. Clock reversal rejects publication. Error
state records the exception class; the original training code can emit its
own warnings or errors. No automatic activation, durable recovery, or broker
installation is supplied. The Stage 4A observer is not wired to this publisher;
future integration must consume the pinned prediction descriptor directly.

## Validation

Set both audited source paths on your Mac, using the existing isolated research
Python and native-runtime library configuration. Example focused command:

```
EO_ENSEMBLE_AUDIT_SOURCE=/absolute/path/to/audited/ensemble_models.py \
OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 \
VECLIB_MAXIMUM_THREADS=1 python -m unittest discover -s tests \
-p 'test_v3_atomic_ensemble.py' -v
```

Linux x86_64: Python 3.13, NumPy 2.3.5, scikit-learn 1.8.0, LightGBM 4.6.0.
28 dedicated tests (8.057s) and 240 combined Stage 3B–4C tests (12.509s), all
passed. Two actual fitted generations (550 and 800 synthetic rows; 32 probes
each) matched all original prediction fields, with numerical values compared
to 12 decimal places. A further real candidate fit test checks old-generation
inference while a trainer owns the slot and after fitting before publication.
Synthetic synchronization fixtures also check in-flight inference during a
snapshot swap, concurrent writer rejection, partial candidate failure, numeric
validation, cold behavior, source pin, copy isolation and clocks. Warnings
from the original ML stack are retained in the test logs. The full Mac target
is 368 tests (340 previous + 28); it has not yet been run.

## Preliminary resource observation

Separate Linux processes, one numerical thread requested, one run per mode,
550 and 800 synthetic rows followed by 200 predictions. Original ensemble:
3.543s fit wall time, 3.539s fit CPU time, 4.832ms median prediction and
190056 KiB peak process RSS. Atomic prototype: 3.260s, 3.256s, 4.808ms and
190340 KiB. This is a small illustrative measurement, not a statistically
reliable benchmark or a claim of speedup. Import overhead and native library
behavior affect process RSS. Larger datasets, concurrent in-flight readers,
allocator behavior, actual Oracle load and ARM64 may change the results.
Two or more generations can coexist while old readers finish. A single trainer
is enforced but no process memory ceiling is established by this prototype.
Native ARM64 resource measurements at realistic training sizes are required.

## Remaining requirements

Preserve production configuration and services, strict gate, allowed hours,
existing databases, V1 telemetry and both scheduled restarts. Compose the
lifecycle and probability previews; add timestamped feature provenance,
verified live identity, receiver expiry and durable pre-outcome receipts;
validate crash/replay and continuous settlement evidence; then evaluate
adaptive session qualification in shadow. Current incumbent training-quality
issues are intentionally not corrected in this parity experiment. Telegram
OPEN/CLOSED alerts, per-chat signal references, threaded WIN/LOSS/TIE/VOID
paper results and session summaries are future work. No SMS, paid services,
real-trade tests or automatic trading. Separate deployment review required.
