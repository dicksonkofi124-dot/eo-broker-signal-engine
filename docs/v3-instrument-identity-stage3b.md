# Stage 3B: offline instrument identity policy

Target repository: `dicksonkofi124-dot/eo-broker-signal-engine`.
Branch: `feature/v3-candidate-ai-integration`.
Expected review base: `ae78d383f7627457502977fc063d511e6bf58c60`.
Adds three files only. No production, receiver, database or dependency changes.

## Evidence and scope

The owner-provided `eo_identity_catalogue_v3.json` report identifies ID 142 as
`EUR / USD` (active) and ID 245 as `EUR / USD (OTC)` (inactive) in the
89-record catalogue at 2026-12-15T18:44:07.531618Z, connection 5.
Both have symbol EURUSD, asset_type 1, asset_groups [4], digits 6.
The same connection reported 575 ID 142 candle updates (whole connection,
not exclusively after the catalogue). No ID 245 ticks were captured there.
This supports provider-label identification, not authentication of liquidity
source, a universal mapping, a switching schedule, or server attestation.
The original report is not included in this source package.

## Offline contract

`parse_record` recognizes only the observed exact ID/name/symbol and field
contract. Changed schema or contradictory records fail closed. The metadata
digest covers selected fields only; it is not a signature or a session proof.
`IdentityPreview` accepts caller-supplied chronological catalogue and tick-ID
observations. Connection generations must be unique within an instance.
An explicit complete catalogue replaces metadata; partial updates merge
records without treating absent IDs as deleted. Unrelated updates do not
refresh the target's expiry. Complete status must be supplied by the caller;
message length alone cannot establish completeness. Invalid records or
clock reversal clear evidence; disconnect and reconnect discard it.
A different observed target asset invalidates cached metadata when the
previous tick is still present. A new metadata record and fresh subsequent
tick are required after that rotation. Regular and OTC previews remain
separate. Unknown assets are rejected. This is a point-in-time policy check,
not a complete feature-window or settlement continuity validator.

The provisional metadata TTL is 120 seconds; tick freshness is 5 seconds.
These are conservative local policy choices, not provider guarantees. A live
implementation must measure update cadence and availability; if metadata
expires it must fail closed, not silently extend the TTL. This policy may
exclude much of the stream when catalogues arrive infrequently.

All outputs explicitly deny live binding and deployment authorization.
No `Binding` object is issued, and no stage 1/2 code is called or modified.
There is no network, browser control, trading, DB, or service interface.
`audit_report` only summarizes the saved report and cannot replay it as live.
The report's candle counts are aggregate, so they cannot establish freshness
or continuity at any particular decision. Offline callers supply inputs;
this module cannot authenticate them. Live integration requires trusted
same-session metadata provenance, selected instrument verification, receiver
epoch/sequence binding, continuous revocation across feature and settlement
windows, crash recovery, durable timestamps, and separate native testing.

## Local verification

From the integration checkout:

    R="$HOME/Project/eo-ai-research"
    "$R/.venv/bin/python" -m unittest discover -s tests -p test_v3_instrument_identity.py -v
    "$R/.venv/bin/python" v3_instrument_identity.py "$R/eo_identity_catalogue_v3.json"

Expect 30 unit tests, and two offline catalogue matches on connection 5.
Combined full suite expected 158 tests (128 previous + 30 new), with the
previously documented Mac dashboard fixtures. The new tests are independent
of model dependencies and use the standard library. Native ARM64 and live
validation are not performed. No model promotion, execution or hour changes.
