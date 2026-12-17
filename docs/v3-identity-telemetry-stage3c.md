# Stage 3C: offline session telemetry contract and continuity harness

Repository `dicksonkofi124-dot/eo-broker-signal-engine`, branch
`feature/v3-candidate-ai-integration`, expected parent
`950db9a96a6349b228131f06cb345121b2d5df0b` (Stage 3B). Three new files only.
No live browser hooks, sockets, receiver, database, trading, or service changes.

## Rationale

Stage 3B's point-in-time validator is not a feature/outcome continuity proof.
The existing Stage 1/2 fixed binding assumes a known future end, which cannot
be honestly established by a catalogue observation with a 120-second TTL.
A past window can be checked only after all its observations arrive. No
provisional future interval is granted here. A later integration must separately
record the forecast before outcome, then validate the remainder or invalidate it.
The Stage 2 harness also requires coverage to decision+310, i.e. 610 seconds
from the start of features, longer than the 603-second nominal market window.

The actual local catalogue report identified both IDs at 18:44:07.531618 UTC
on connection 5, and its last ID 142 tick was 18:47:29.814577 UTC. No further
target metadata appears in that connection's captured catalogue updates.
With the provisional TTL the record would expire at 18:46:07.531618 UTC.
These aggregate observations do not prove continuous identity or permit a live
binding. No TTL extension or automatic catalogue refresh is proposed here.

## New isolated protocol

`event()` constructs a sanitized version 2 envelope: epoch, strictly increasing
sequence, dropped count, unique connection generation, event timestamp, kind.
Kinds: open, close, select, catalogue (explicit complete flag), tick, sample.
Catalogue output includes only eight allowlisted public fields for IDs 142/245;
other records, arbitrary fields, URLs, account data and raw frames are excluded.
The producer must validate an actual selected instrument and actual connection
provenance before any future integration. Completeness is an explicit input,
not inferred from batch size. The existing version 1 exporter and receiver
are untouched; never send these new envelopes to the current V1 socket.

`OfflineSessionTrace` accepts one epoch from sequence 1, with zero dropped
messages. Each event also requires a caller-supplied receive timestamp, at most
2 seconds after the event (provisional policy). Unknown fields, wrong version,
sequence loss, dropped count, foreign epoch, stale generation, clock reversal,
malformed messages or mismatched selected asset poison the trace; it cannot
resume. A new trace has no inherited evidence. Generation reuse is rejected
within a trace. A live design must persist generation/epoch fences and authenticate
the writer; these in-memory guards alone cannot prevent replay across restarts.
Opening, closing or changing selection invalidates prior identity. Require fresh
selected-asset metadata after selection; this conservative choice may reduce
coverage. An inactive record or explicit complete catalogue omitting the
selected asset invalidates it; unrelated deltas do not renew expiry. Only a
matching active metadata refresh before expiry preserves existing continuity.
Tick freshness stays 5 seconds; expired metadata/ticks reset continuity.
Samples must match the last tick; they cannot extend identity coverage. The
start of coverage is the first eligible received tick, never backdated.
`covers` checks only the current uninterrupted REGULAR interval, through an
already received tick; expiry or revocation discards it. OTC remains excluded.

This is intentionally a separate policy harness that reuses Stage 3B's
`parse_record` and TTL constants, not its `IdentityPreview` state machine.
It does not issue a Stage 1 `Binding`, change a ledger, compute model predictions,
or provide sample-count/gap/feature/outcome validity checks. All inputs and
receive times can be synthetic or replayed by callers. All status outputs deny
live binding and deployment. Matching identity is not proof of price accuracy,
liquidity source, profitability, or provider guarantees. Future work must join
actual accepted ticks and samples to their selected connection, separate
transport delivery from production control flow, measure freshness/overhead,
and atomically invalidate pending outcomes on discontinuities. No transport
or provider requests implemented. No real trades, promotion or hour changes.

## Verification

New tests are standard-library only. In the review checkout:

    R="$HOME/Project/eo-ai-research"
    "$R/.venv/bin/python" -m unittest discover -s tests -p 'test_v3_identity_telemetry.py' -v

Expected 40 tests. The combined identity-only suite is 70 (30 Stage 3B + 40).
Run the full repository suite with the documented Mac dashboard fixtures
and candidate artifact/runtime; expected 198 tests. Container verification
covers the new tests and actual Stage 3B source/tests from the verified archive;
full suite, native ARM64, actual provider telemetry and crash-safe integration
remain pending. The 603-second test uses synthetic metadata renewal each minute,
not a measured provider renewal cadence or evidence of any live window.
