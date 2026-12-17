# V3 candidate adapter — stage 1 offline review

Repository `dicksonkofi124-dot/eo-broker-signal-engine`; exact review base
`bfc79828448d2b3624033c3333d9d2bbd3ee798e`; branch
`feature/v3-candidate-ai-integration`. No existing file or service is modified.
The adapter is not connected to the receiver, does not bind a socket, and has
no database, provider, Telegram, order, promotion or schedule interface.

## Contract

`FrozenPredictor` pins both the complete byte hash and canonical JSON ID of the
previously reviewed candidate artifact. It loads only LightGBM (the prior
selection-stage winner), compact MLP (secondary exploratory comparator) and
neutral probability; uses one cached native LightGBM booster, one thread,
no training, and no pickle. The artifact and raw learning data are deliberately
not committed. The previous candidate package is required for parity tests.

`PreviewAdapter` consumes copies of v1 tick/sample messages, with an external
`Binding` carrying epoch, asset ID, start/end and evidence digest. A supplied
binding is NOT independently verified by the adapter; a hash of an assertion
is not proof of identity. Real bindings require independent evidence linking
provider instrument metadata to the numeric ID and session/epoch, with a
verified spot designation and continuous validity. No such binding exists yet.

The adapter checks message types, price range, capture age, tick/sample price
and timestamp agreement, sequence and dropped counters, sample/tick gaps,
and tick jumps. It clears history on breaks and requires a fresh window. It
uses 20 rank-spaced points from samples in the 300 seconds ending at the
common minute decision (>=240 samples, >=270 seconds span). This fixed cutoff
is slightly stricter than the old candidate replay's last-sample anchored
window. The numerical feature formula is identical; cyclic time uses the
common decision timestamp. There is no fallback to latest ticks.

The fixed grid anchor must be supplied before evaluation, on a minute boundary
at least 900 seconds after the already-inspected ledger export at
2026-12-15T17:03:16.293379Z. Common decisions occur every 660 seconds (minute
aligned >=610 s). Missing decisions are not replaced. Two existing V3 300s
artifact IDs must be present, with the same epoch, asset, entry and decision,
valid probability and recorded time in [decision,decision+1]. Exact entry
match is intentionally conservative. The binding must cover the feature and
settlement window. A preview is explicitly labeled OFFLINE_PREVIEW_NOT_PROSPECTIVE;
input records may be synthetic or historical, not a durable live receipt.

## Local verification

From a clean checkout, use the existing Mac research interpreter and OpenMP
runtime, not the production VM. Example:

```sh
R="$HOME/Project/eo-ai-research"
EO_CANDIDATE_PACKAGE="$R/eo_candidate_pipeline" \
DYLD_LIBRARY_PATH="$R/native-runtime" OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
"$R/.venv/bin/python" -m unittest discover -s tests -p test_v3_candidate_adapter.py -v
```

All 18 tests should pass, including `test_real_artifact_parity` (must not skip).
Parity covers 12 deterministic input windows for all three selected models,
and a complete synthetic common-decision preview. No claims about live data
or profitability follow from these tests. Broader existing V3 tests and
server ARM64/native library compatibility remain separate review requirements.

## Next stage (not implemented)

Do not deploy this stage. Build a reviewed receiver adapter with the existing
single socket owner, keep the existing four V3 models and tables intact,
validate binding continuously, use the same entry and closest sampled outcome
as V3 (including its five-decimal ties and +/-3 s tolerance), persist candidate
probabilities durably before outcomes with actual recording times and a
restart-safe ledger, handle invalidations, and measure fail-isolated CPU and
memory. Earlier candidate replay used a different first-after-due settlement
rule: it must not be silently used for the paired live comparison. Version
incumbent production forecasts prospectively at identical decisions; the
current API snapshot cannot prove matched probabilities. No existing
probabilities should be reconstructed as if live. Only after separate
review/authorization may any research service configuration or receiver code
change. Preserve production, cron, strict gate, allowed hours, prior PRs,
existing database and dashboard. No real trade tests or execution.
