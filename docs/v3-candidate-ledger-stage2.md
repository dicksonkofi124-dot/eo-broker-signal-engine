# V3 candidate ledger — Stage 2 offline harness

Review branch `feature/v3-candidate-ai-integration`; parent commit
`b0510773a446cd8e4585a01ec982033efd80e45b`. Additive only. Stage 1 is unchanged.
No receiver integration, production changes, or live use authorized.

## Contract

`OfflineLedger` creates a dedicated `candidate-stage2.sqlite3` in an absolute,
owner-only (0700) directory. The file must be owner-only (0600), a regular file
with one link. Creation uses exclusive file creation; reopening checks the
schema/version/anchor/artifact identity read-only before writing. A cooperative
file lock on a separate 0600 `candidate-stage2.sqlite3.writer.lock` inode
excludes a second writer. The lock is never unlinked during normal use.
The original Stage 2 placed the flock on the SQLite file, causing all 32
ledger tests to fail during initialization on the owner's Mac. The sidecar
separates application locking from SQLite byte-range locks. Do not delete
or replace the sidecar while any writer may be active. Assumes a private directory and trusted
local caller, not a hostile filesystem or an authenticated append-only log.
SQLite uses transactions, foreign keys, rollback journaling and synchronous FULL.
Existing shadow databases are never adopted. Do not use a production directory.

A fixed 660-second decision grid is declared before its first decision, after
the previously inspected evidence cutoff. Record uses the Stage 1 adapter's
offline preview and stores all five probabilities together with the binding,
features, entry and both V3 reference records. The clock is sampled after
prediction calculation and before the insert. This is a **pre-commit recording
time**, not independent evidence of the disk commit time. A duplicate or reversed
grid decision, pending prior window, wrong attribution or late record fails.
No historical preview becomes a prospective receipt. Clock injection exists
for deterministic tests, and the mode is always OFFLINE_STAGE2_NOT_PROSPECTIVE.

Resolution imports `shadow_feed.sampled_outcome` from the existing repository:
closest sample within +/-3 seconds of the 300-second due time, later sample
wins equidistant ties, price equality at five decimals yields label -1. The
supplied V3 outcome must agree exactly with the recomputed sample and label.
Resolution is accepted only after the full tolerance window and by due+10;
this intentionally conservative rule can exclude some real V3 receipts. The
binding must cover the feature and resolution interval. A terminal outcome is
inserted once, not updated. Invalidation records a reason without a label;
reopening a valid ledger invalidates unresolved decisions as `restart`.
An unrelated database, incompatible marker, clock reversal or unresolved hot
journal can fail closed on reopening. No recovery of damaged or hot-journal
files has been validated. Do not delete or repair evidence automatically.

## Verification

Container tests use the exact Stage 1 adapter file and tests from the reviewed
package, synthetic events/clocks/predictors, and a local extracted copy of the
V3 `sampled_outcome` function (with a numeric validation helper). They do not
exercise the complete V3 checkout. On Mac, run the new tests against the actual
repository implementation of `shadow_feed` and the existing Stage 1 tests.

```sh
R="$HOME/Project/eo-ai-research"
EO_CANDIDATE_PACKAGE="$R/eo_candidate_pipeline" \
DYLD_LIBRARY_PATH="$R/native-runtime" OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
"$R/.venv/bin/python" -m unittest discover -s tests -p 'test_v3_candidate_*.py' -v
```

Expect 55 tests (37 ledger + 18 adapter), no skips; real artifact parity must
pass. The ledger tests use synthetic predictions. Repeat the full 128-test
suite with the previously documented Mac /proc fixtures after targeted tests.
The five added tests cover the separate inode, read-only reader access,
lock persistence, cross-process exclusion and release, and unsafe lock paths
and permissions. Mac re-verification and native ARM64 testing are pending.

## Remaining gates

This is a storage/settlement harness, not a live prospective data pipeline.
Caller-supplied identity bindings, V3 records and settlement samples remain
unverified assertions. Continuous identity/stream validation, invalidation on
feed interruptions, durable source receipt timing, missed-grid accounting,
crash/power-loss tests, native ARM64 parity, and fail-isolated integration with
the single socket owner must be implemented/reviewed separately. Rejected
settlement receipts leave the decision pending until explicit invalidation or
reopening. No automatic live event ingestion or outcome polling is present.
Incumbent production probabilities are absent: the V3 references are frozen
research logistic models, not the production AI. No model promotion, allowed
hours change, existing ledger migration, cron change or deployment authorized.
