# Stage 4B — offline online logistic probability attribution

Offline research only. Not a production patch or authorization for deployment,
provider access, signal publishing or trading. Starting research commit:
`412c4559f6d38119f841b51e8cd960600a89f984`.

## Source audit

Owner-supplied production broker SHA256:
`31e9c418b19e5440f805614e021f543a715351956887a720ad7fe4295360d5e1`.
The online model is implemented directly in broker.py. RunningStats standardizes
features using mutable mean/variance and a sample counter. OnlineLogisticModel
uses weights and bias, and updates normalizer state before the gradient step.
`load_dict` can replace numerical state without advancing the update counter,
and an exception during load can leave partially modified state.

Three direct inference call sites are present: Jarvis.evaluate_sequence (ready
fallback), execution_loop (warm-up status inference), and HorizonTracker.add_sample
(learning observations once at least 30 updates exist). The 5-minute tracker
shares Jarvis's model; do not count them as separate model states. Other trackers
have their own models and horizons (30, 60, 900, 3600 seconds). The gradient-step
probability inside update is not a prospective prediction and is not collected.
The execution path may use a 300s window or latest-price fallback; the original
status value is rounded and can be reconstructed from edge rather than being
the exact return. No signal decision or gate behavior is changed here.

## Preview implementation

The source hash guard precedes exact single-anchor replacements in memory. No
raw production source is included or distributed by this package. Extracted
pure-Python classes and functions execute in a restricted fixture namespace
with literal constants from the audited snapshot and synthetic input data.
The entire broker is neither imported nor run. No browser, credentials,
external network, database, real Telegram or service calls are involved.

The preview wraps the three actual probability call sites and the model update
and restore entry points. Each original method is called once. Returned
probabilities and original exceptions are preserved. An explicit fixture
observer is bound to one model object; no environment activation or production
observer is provided. Separate trackers require separate collectors; the
shared Jarvis/5m object must share one collector. Stage 4A and 3F transformations
are not yet composed with this preview.

An immutable receipt contains unique prediction, epoch and model identifiers,
model name, observed mutation generation, update count, state origin, input
vector and SHA256, exact probability, inference times, entry and horizon. The
state hash uses a domain separator, pinned broker source hash, unsigned 64-bit
counters and big-endian binary64 weights, bias, normalization mean/variance,
and L2 coefficient. It identifies the numeric state in the fixture, not its
historical training corpus, external artifact or runtime implementation. Initial
and restored lineage is explicitly unverified. Even observed subsequent updates
do not authenticate earlier training history. Execution receipts hash the input
price vector; tracker receipts have only features because add_sample receives
no timestamped input window. Entry/horizon do not prove continuous instrument
identity or actual settlement. Warm-up status receipts are not signal candidates.

A short metadata lock protects mutation revision, active count and state checks;
no lock encloses original model calls. Attribution rejects overlapping updates,
failed/partial mutations, unexpected state changes, wrong model or horizon,
invalid numeric values, input changes, inconsistent clocks and capacity overflow.
This is a fixture-level observation contract, not synchronization or correction
of the incumbent's algorithm. Arbitrary uninstrumented transient mutations or
replaced Python methods are not authenticated by numeric state snapshots.
Bounded memory (default 4096 records per collector) is not durable storage.

## Validation

```
EO_BROKER_AUDIT_SOURCE=/absolute/path/to/audited/broker.py \
python -m unittest discover -s tests -p 'test_v3_logistic_attribution.py' -v
```

35 dedicated tests cover actual extracted model state and probability parity
after synthetic updates, same-count restore, partial restore/update errors,
state mutation and overlapping worker updates, three call sites, shared model
attribution, distinct horizons, actual tracker resolution/update, source guard,
protected AST and unchanged original mutation bodies. Combined Stage 3B–4B
suite: 212 tests. Full Mac regression target: 340 (305 prior + 35 new).
No native ARM64, real fitted ensemble parity, or live state provenance tested.

## Remaining requirements

Stage 4C: atomic ensemble publication and parity/concurrency tests. Compose
lifecycle and both probability previews, establish timestamped feature identity,
trusted live instrument evidence and receiver expiry, durable pre-outcome
receipts and crash/replay safeguards; then prospective adaptive-session research.
Telegram-only OPEN/CLOSED alerts, per-chat original message attribution,
threaded WIN/LOSS/TIE/VOID paper results and session summaries remain future
requirements. No SMS, paid services, auto trading, changes to strict gate,
configured hours, production models, existing databases or scheduled restarts.
