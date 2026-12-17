# Milestone 2 — Adaptive Session Manager

Shadow-only session policy for the existing integrated evidence journal. No
production source changes, scheduled restarts, Telegram calls or live gate
activation. No third-party dependencies. The policy does not consult UTC hours.

## Interface

Create `SessionManager` using an absolute `adaptive-session.sqlite3` path in a
private mode-0700 directory. It creates a separate SQLite state/event database
with FULL synchronous writes and a cooperative sidecar writer lock. On reopening,
any prior OPEN is closed atomically with a CLOSED event and a cooldown. Each
OPEN has a unique session ID; events have ordered integer IDs for milestone 3.
Call `poll_integrated(integrated, atomic_model, risk_ok=...)` on the single
fixture event loop at least every five seconds, including during feed silence.
Caller must supply a current risk decision; no permissive default. The adapter
uses IntegratedEvidence.poll, trace status, latest observed sample and the atomic
publisher descriptor. `evaluate` also supports deterministic offline replay.
`status` is the last evaluated state, not an independently timed watchdog.
Every result explicitly sets live_gate_open and deployment_authorized false.

## Provisional shadow policy

- 30 minimum non-tie resolved execution forecasts, latest 60 qualifying rows,
  maximum age seven days. Fixed 660-second predeclared grid and 300-second
  horizon. No learning or fallback-window forecasts. Only High confidence and
  absolute probability edge >= 0.035. Fixed audited incumbent source cohort;
  sequential generations may contribute prospectively. This evaluates a
  retraining policy, not the performance of an individual fitted generation.
- Wilson lower bound with z=1.96 >= 1/(1+0.85). This does not establish a true
  edge under serial dependence, adaptive repeated testing or distribution shift.
- Verified regular continuity, tick age <=5s, sample age <=3.5s, current health,
  ready model, supplied risk permission. Sixty seconds continuous qualification,
  five-minute cooldown. Missing health, changed continuity or poll gap closes
  immediately on evaluation. Evidence/storage errors disable further evaluation
  until restart. A database write failure may prevent a durable close event;
  consumers must check freshness and never rely on a stored OPEN alone.
- No proof of authenticated live risk, quote payout, independent outcomes,
  notification delivery, or crash/power-loss durability. Existing source hash
  is not fitted-state or training-corpus authentication. Seven-day lookback,
  confidence filter, dwell, cooldown and cohort pooling are provisional design
  choices; do not tune on the prospective holdout. The strict live gate and
  allowed-hour configuration remain unchanged. Real receiver scheduling,
  isolation, risk wiring and native ARM64 acceptance belong to milestones 4/5.

## Tests

Run `python -m unittest discover -s tests -p test_v3_adaptive_session.py -v`.
Synthetic SQLite fixtures reproduce the committed integrated journal columns;
fixture adapter uses the actual interface shape but not live feed or fitted model.
Full existing checkout regression target: 419 tests (392 + 27). No claim that
this full suite has run in the isolated package directory.
