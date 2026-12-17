# Milestone 1 — integrated AI evidence and durable research journal

## Fixed scope

Owner's agreed remaining roadmap (2026-12-16): (1) complete AI integration,
(2) Adaptive Session Manager, (3) Telegram and dashboard, (4) final system
validation, (5) controlled production deployment. No new standalone milestones
without owner approval. Reuse existing components; consolidate changes and tests.

Starting review head: `0a9bea11b29f00e29b93dde9a170e4dfc2ad13a1`.
This deliverable is the combined **offline** integration and evidence journal.
It does not install a live producer/receiver, authorize model promotion or send
signals. Live integration/operational acceptance remains within milestones 4/5.

## Implementation

- `v3_integrated_broker.py`: independently verify the original broker SHA256 and
  compose existing lifecycle and logistic source previews. Compile only chosen
  fixture methods/classes, not the complete broker or its constructors. Capture
  actual execution and learning calls and distinguish 300-second rank-spaced
  windows from latest-20 fallback. Retain original prediction return objects.
- `v3_integrated_evidence.py`: consume sanitized V2 events from the existing
  lifecycle producer, verify regular instrument continuity, compare exact
  timestamped history to observed samples, require the same latest tick entry,
  and reject stale, missing, conflicting or pre-identity samples. Use the atomic
  publisher's returned generation descriptor, not a later active snapshot;
  use the shared logistic observer for Jarvis and the 5m tracker. Warm-up status
  and other horizons do not enter the five-minute research ledger.
- Frozen candidate probabilities are recorded alongside the incumbent execution
  ensemble only when the exact 300-second window is available. The candidate
  uses its pinned artifact and clock features at the declared slot. This is not
  yet a live matched comparison with the two existing V3 artifact forecasts.
- Dedicated private SQLite journal `integrated-evidence.sqlite3`, synchronous
  FULL, separate persistent writer lock, explicit creation, predeclared 660s
  grid and one durable reservation per slot/purpose. Record before settlement;
  no replacement attempt after abstention or failure. Forecast rows include
  model descriptor, probability, features, exact sampled window and identity
  metadata. Terminal outcome is unique per forecast. Validate stored entry and
  due time, finite ordered samples and no future samples; choose nearest sample
  within +/-3s (later on a tie); round to five decimals for ties. Wait through
  the right edge of the settlement window. Invalidate pending on continuity
  loss, expiry, evidence failure, late settlement or journal reopening. An
  exporter epoch cannot be reused. Original databases are not opened or adopted.
- Fixture-level evidence exceptions are separated from incumbent inference.
  The previous in-memory logistic receipt collector is drained by the single
  event-loop owner. No activation by environment switch. No trading or Telegram
  publication in these tests. The journal's low-level API assumes trusted replay
  callers; it is not a security boundary or an external attestation service.

## Validation and limitations

Linux x86_64: 282/282 targeted regressions (25.909s), including 24 new integrated
journal/broker tests, 18 candidate adapter tests and 240 previous identity/model
regressions. Tests exercise actual extracted execution/learning methods,
real fitted ensemble and pinned frozen candidate, shared logistic identity,
navigation/expiry voiding, timestamped window matching, in-memory source guard,
disabled behavior, journal errors, durable reservations, duplicate/replay
protection and abrupt subprocess exit followed by restart invalidation. The
broader 319-test isolated run had 18 errors, all missing `shadow_feed` imports
from the original V3 checkout in the legacy ledger tests. No replacement stubs
were used. All new tests passed in that run. Full owner checkout target: 392
(368 previously passing plus 24); use the same scoped macOS dashboard fixtures.
Original ML warnings retained. Source snapshots and candidate artifact remain
local and are not shipped in this package.

Logical replay time is not independently authenticated live time. SQLite commit
and abrupt exit testing do not prove power-loss behavior. Evidence processing
and synchronous writes are in a fixture, not a production fault-isolated
receiver; the real producer's metadata renewal cadence and receiver expiry
must be tested. Timestamped samples are checked against the observed fixture
trace; there is no real Oracle identity or runtime provenance attestation.
Exact model generation descriptors do not hash all fitted estimator internals
or authenticate the training corpus. The old V3 paired ledger is unchanged.
The fixed slot and actual broker inference can differ by up to one second;
settlement is research-grid settlement, not a broker-confirmed trade result.
The existing strict gate, allowed hours, services, model files, datasets, V1
telemetry and both scheduled restarts are not changed. Production authorization
is explicitly false. Native ARM64 resource and integration testing, prospective
performance qualification and deployment approval remain within the agreed
five milestones. No SMS, paid infrastructure, automatic trading, or live
signal publication authorized by this package.
