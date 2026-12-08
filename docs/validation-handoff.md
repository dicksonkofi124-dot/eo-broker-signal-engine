# Validation handoff: historical archive versus live feed

## Fixed-cutoff independent numerical reproduction, 2026-12-08

Processed private archive locally: 1,530,278 raw ticks, 1,523,079 retained; 11,295 180-second windows and 11,145 300-second windows. Fixed cutoff 2026-12-02T00:00:00Z, evaluated previously explored Dec 2–7. Local independent implementation reproduced the committed offline protocol, not a byte-identical repo checkout. Versions numpy 2.3.5, pandas 2.2.3, sklearn 1.8.0.

| Horizon | Train | Scored | Ties | Full accuracy | Reduced accuracy | Full log loss | Reduced log loss |
|---|---:|---:|---:|---:|---:|---:|---:|
|180|5630|1210|119|0.501653|0.515702|0.696301|0.692658|
|300|5593|813|65|0.499385|0.507995|0.698817|0.695285|

Both numerical models reproduced sklearn probabilities to maximum absolute error 1.11e-16. Neutral log loss 0.693147. Six occupied days are below the 20-block engineering minimum; no candidate promotion or live use. Counts across horizons are dependent.

## Source and settlement constraints

Production main at 9756e2e archives only ts_utc and price; it does not preserve the asset ID or source type on each row. The raw archive flushes every 500 ticks or approximately 60 seconds, so cannot be treated as an authenticated fresh live event stream. Production also uses a separate one-second sampled history and nearest price within three seconds at expiry, with Python round(price,5) for ties. Historical replay instead uses first tick on/after expiry up to ten seconds late and floor(price*1e5+.5). Historical scores do not establish production-equivalent settlement. The sampled_outcome helper mirrors closest-sample selection given the actual history available at resolution, not a reconstruction of that history from raw ticks.

## Offline interface and remaining boundary

FeatureBuffer accepts explicit asset-tagged ticks, rejects identity mismatch, out-of-order events and conflicting timestamps, resets on invalid prices or large gaps/jumps, and computes the same past-only feature function as the replay. It never connects to a provider, writes signals, or proves the caller's capture timestamps. A real adapter needs an authorized, verified source with asset identity and actual sampled settlement history. Do not connect to a live account or share credentials.

ARM64 CI uses the standard Ubuntu ARM runner in the public repository; this validates the offline code and dependencies, not the production browser/runtime on Oracle.

## Read-only server handoff

Run on the existing Oracle host, without editing services or files:

    uname -m
    python3 --version
    systemctl show eo-broker -p ActiveState -p SubState -p WorkingDirectory --no-pager

Confirm the broker chart displays spot EUR/USD, whether asset selection is fixed or auto, and which price source is used. Do not expose .env contents, tokens, account/session IDs, cookies or complete service environments. A separate shadow process or production instrumentation requires explicit authorization. Freeze candidate artifacts and the evaluation protocol before collecting genuinely unseen observations; minimum 20 occupied blocks is not a guarantee of statistical power. No automatic promotion.
