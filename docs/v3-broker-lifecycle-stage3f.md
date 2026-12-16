# Stage 3F — source-pinned lifecycle patch preview

Offline review only. Not a deployable patch, live binding, provider permission, or
approval to change services. Base research commit: `1b610ef491f5fac9342de19ad86f1fe471b1345d`.

## Scope

`preview_source(path)` requires the exact Stage 3E audited broker SHA256
`31e9c418b19e5440f805614e021f543a715351956887a720ad7fe4295360d5e1`.
It builds and syntax-checks a transformed copy in memory only. It never writes,
imports or runs the complete broker module. `lifecycle_fixture_class` compiles
only the selected feed methods in a synthetic namespace. No actual browser,
external network, account, secrets, Telegram calls or production archive access.

The preview retains the original direct WebSocket callback when the observer is
absent. It contains no environment activation, import of the fixture observer,
or production binding API. The new lifecycle observer accepts Stage 3E synthetic
sockets only. No live observer is instantiated. Tests execute the actual audited
launch, health-monitor, price acceptance, sampler and stop methods with mocked
browser/context/page and clocks; datagrams stay on a private temporary local
socket. The original V1 emission remains in place before research hooks.

## Lifecycle rules

- Browser relaunch revokes evidence before closing the prior context.
- Context close, selected page close/crash or main-frame navigation revoke
  matching evidence. Subframe navigation and unrelated page closure do not.
- Existing health-monitor reload and all three selection attempts revoke
  evidence before navigation. No attempt implies successful selection.
- Closed/revoked socket registrations cannot be reused. Old-context callbacks
  cannot register eligible sockets. A late accepted foreign tick terminates
  research; legacy price processing remains unchanged.
- Selection assertions are explicit fixture inputs. Rebinding starts a new
  logical generation and requires new catalogue/tick evidence. No inference
  from price range, asset ID or UI label alone.
- A local close delivery failure stops the test exporter without interrupting
  legacy reload. Receiver timeout/revocation remains mandatory.
- Socket registration history is bounded at 4096 per observer, held by object
  identity to avoid reuse. No automatic reconnect of failed research transport.
- Observer exceptions terminate research without blocking the tested V1 path.

## Validation

From the existing research branch, supply the private audited source, not a
committed broker copy:

```
EO_BROKER_AUDIT_SOURCE=/absolute/path/to/audited/broker.py \
python -m unittest discover -s tests -p 'test_v3_broker_lifecycle.py' -v
```

The new 27 tests cover mocked lifecycle behavior and protected method AST
parity (execution, learning, settlement, gate, filters, existing navigation,
Telegram broadcast). Combined Stage 3B–3F: 146 tests. Full Mac suite target:
274 (247 prior + 27 new). These are not real Playwright or native ARM64 tests.
An initial reload fixture failed because it delayed reading the close datagram
until after a three-second simulated sleep, exceeding the existing two-second
receipt bound. The fixture now drains pending events before advancing the fake
clock; the transport/receiver timing rules were not relaxed.

## Remaining blockers

Actual permitted feed access and trustworthy same-session selection evidence;
real Playwright lifecycle and metadata cadence/completeness validation; receiver
expiry after lost close, persistent replay fences, durable pre-outcome receipts;
continuous feature/settlement identity; model generation and probability
capture; native ARM64 resource testing and separate deployment review. Synthetic
observations and a successful local send are not durable prospective evidence.
The source preview is not written to disk by this package. Do not copy a generated
preview into production or attach a fixture observer to a running broker.

Owner-approved future scope: strict qualification retained; all-hours adaptive
policy evaluated in shadow; Telegram-only OPEN/CLOSED alerts, per-chat original
message attribution and threaded WIN/LOSS/TIE/VOID paper outcomes; session
summaries; no SMS or paid services. Existing hours, models, databases, V1 channel,
and both scheduled restarts remain unchanged until separately reviewed.
