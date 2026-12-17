# Stage 3E — source-pinned offline broker observation replay

Status: offline research only. No live binding, deployment or trading authorization.

## Scope

The production broker snapshot supplied by the owner has SHA256
`31e9c418b19e5440f805614e021f543a715351956887a720ad7fe4295360d5e1`.
Its original V1 exporter has SHA256
`fb181b7fb3abbdf17bd12b1d8a424764fa61611756ea952707d98849a26fd8f4`.
Stage 3D transport source has SHA256
`21858f8cc0cf0e4eef709bd4017e7c2a9a096330100804914e2057d24a0bca8b`.

The replay harness verifies the exact broker hash, extracts four production methods
(`_on_frame`, `_accept_price`, `_sampler_loop`, `has_fresh_price`) using AST source
segments and compiles them in a fixture namespace. Minimal replay-only substitutions
carry a synthetic connection object through the parser to the accepted-tick hook,
and place sample hooks after V1 emission. The original `_on_ws` registration is
replaced in the harness with connection-specific synthetic callbacks; no actual
Playwright objects are accepted. This is NOT a production patch. No broker module
import, provider connection, browser, credentials, orders, signals, Telegram calls,
service changes or actual production archive writes occur in tests.

Fixture selection is explicit and must precede matching catalogue observations.
The selection assertion is not evidence of real UI selection, nor inferred from
price ranges. Catalogue messages are bounded and allowlisted by Stage 3C; no
completeness claim is inferred. Only same-connection accepted ticks and exact
matching samples enter the independent Stage 3D test socket. Foreign accepted
ticks, malformed observations and failed transport terminate the research exporter;
legacy V1 fixture behavior remains independent. No raw payload is persisted.

## Running tests

Use an isolated local checkout at Stage 3D or later, with Stages 3B–3D present.
Set `EO_BROKER_AUDIT_SOURCE` to the private audited broker.py copy. Do not commit
or distribute that source file. A missing or changed snapshot fails the source-bound
tests; this dependency is deliberate and must be supplied for full-suite runs.

```
EO_BROKER_AUDIT_SOURCE=/absolute/path/to/audited/broker.py \
python -m unittest discover -s tests -p 'test_v3_broker_observation.py' -v
```

The replay uses real local Unix datagrams and synthetic clocks, not wall-clock
market timing. No external network requests are required. Existing V1 parity
checks cover fixture paths only, not all production behavior. Do not enable live
telemetry by copying these files into production.

## Outstanding engineering gates

- Real provider permission, actual session/selection attribution and lifecycle
  hooks (including reload, page change, browser relaunch, concurrent sockets).
- Real metadata cadence, complete-vs-delta semantics and clock discipline.
- Receiver-side timeout/revocation on exporter failure; local shutdown cannot
  guarantee a close datagram arrived. Durable receipts and persistent epoch fences.
- Continuous sample/feature/outcome identity; prospective receipt before expiry,
  not a future coverage assertion. No production model probability capture yet.
- Native ARM64 validation, CPU overhead testing and separate deployment review.

## Approved project direction (requirements only, not implemented here)

Maintain strict qualification; evaluate an all-hours adaptive session policy in
shadow before removing configured hours. Telegram-only session open/close
notifications; no SMS, no paid notification service. Persist per-chat original
message IDs and unique signal IDs; publish WIN/LOSS/TIE/VOID as replies to the
correct original paper signal, including pending outcomes after closure. Track
session summaries, consent/subscription state, rate limits and ambiguous delivery.
Preserve both scheduled restarts, existing V1 services and data, and current
production gate and hours until reviewed replacement approval. No live signal
changes or automatic trade execution in this stage.
