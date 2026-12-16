# Stage 3D: isolated local identity telemetry producer

Repository: `dicksonkofi124-dot/eo-broker-signal-engine`.
Branch: `feature/v3-candidate-ai-integration`.
Parent: `c97e9f4cab10fad32beff4dc602e7c4637ecdfae`.
Three new files only. No broker, V1 exporter/receiver, model, database,
configuration, dependency or service changes. Offline local transport testing
only, not an authorized live telemetry deployment.

## Transport contract

`IdentityExporter` defaults to disabled with no socket creation. Explicit
activation needs an existing local Unix datagram socket named
`eo-identity-v2.sock` in an owner-only (0700), non-symlinked directory; the
socket must be owner-owned mode 0600. Paths are absolute, normalized and
shorter than 104 encoded bytes. The exporter does not create or unlink socket
paths. It connects a nonblocking datagram socket to the destination, rather
than repeatedly looking up a potentially replaced path. Never point it at
V1's `feed.sock`. These are cooperative local permissions, not authentication
against a malicious same-UID process; no persistent anti-replay fence or
peer-credential verification is implemented here.

The API requires a single serialized caller to explicitly identify the chosen
market connection and its selected instrument. `open(at)` creates an opaque
connection generation; `select`, `catalogue`, `tick`, `sample`, `close` require
that generation. A close must precede opening another. Selection is never
inferred from price range. A sample must exactly match the last emitted tick's
asset, price and capture time. Selection changes discard the cached tick.
Catalogue records pass through the existing Stage 3C bounded allowlist and
strict validator; `complete` defaults to false and must only be true when
completeness is independently established. No raw frame retention.

Each explicitly constructed enabled instance has a fresh epoch and strictly
increasing event sequence. Timestamps must be chronological and at most two
seconds behind the injected producer clock (same provisional limit as Stage
3C). The receiver must separately measure actual receipt time. Generation
count is capped at 4096 per epoch and wire payload at 4096 bytes; catalogue
validation is limited to 2048 input rows by Stage 3C. There is no internal
queue, retry, reconnect loop, filesystem write or provider network call.
Synchronous validation, initialization filesystem operations and local kernel
calls still have cost; no hard real-time or measured Oracle overhead guarantee.

Malformed observations, wrong generation, stale/future timestamps, full
socket buffers, short writes and transport exceptions stop the exporter and
close its local socket. No automatic restart or retry. The sender's dropped
counter is local: a failed send cannot guarantee notification to the receiver.
The receiver must expire continuity on silence and independently invalidate
pending records, including on process crash. Explicit `close` emits a lifecycle
event; `shutdown` only releases the local socket. Neither implies acknowledged
or durable receipt. Do not use sender success as a prediction receipt.

## Integration blockers

The committed broker callbacks currently pass the frame payload without the
WebSocket generation into `_on_frame`. The exact running Oracle source may
differ from the branch (local recovery patches). Do not install or wire this
module yet. A later read-only source audit must identify actual selected
connection lifecycle, accepted ticks, samples and metadata; distinguish
incidental sockets; confirm no inferred selection or catalogue completeness;
then review explicit V1/V2 attribution and fault containment. V2 epoch and
sequence are independent of V1 and cannot be joined by timestamps alone.

The transport test demonstrates 610 seconds of synthetic identity coverage
using one-second ticks and matching metadata every 60 seconds. It does not
prove provider renewal cadence, continuous live identity, or solve the fixed
future Binding contract in Stage 1/2. Retain the 120-second metadata TTL,
5-second tick freshness and 2-second delivery-delay policy. A subsequent
ledger design must record pre-outcome probabilities durably, then validate
observed coverage and terminally invalidate on loss, never grant future
coverage. No live identity bindings, predictions, signals, trade execution,
model promotion or schedule changes authorized. No new provider requests.

## Tests

Run from review checkout (standard library; no extra dependencies):

    R="$HOME/Project/eo-ai-research"
    "$R/.venv/bin/python" -m unittest discover -s tests -p 'test_v3_*identity*.py' -v

Expected 101 tests (70 prior + 31 new). Linux container tests used actual
Stage 3B/3C source with matching package checksums and real temporary Unix
socket endpoints. Simulated clocks, synthetic catalogue/price events, and
mocked backpressure/short-write faults. Mac and native ARM64 compatibility
are unverified; full repository regression expected 229 tests with the
previously documented Mac dashboard fixtures and pinned candidate runtime.
