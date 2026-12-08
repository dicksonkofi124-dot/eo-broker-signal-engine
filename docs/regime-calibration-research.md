# Regime and chronological calibration experiments

Exploratory archive replay: December 2–7, 2026; 1,523,079 validated ticks. Same previously examined dataset and five-decimal assumed settlement as earlier research. Not a holdout, not a production release.

## Regime analysis

Full 18-feature logistic model; thresholds fitted on training rows only, with labels resolved strictly before the test day. Trend uses normalized 15-minute momentum f10: >1 up, <-1 down, otherwise range. Volatility uses training terciles of f11 (15-minute realized volatility); equal boundary values belong to middle.

| Horizon | Regime | Non-ties | Accuracy | Log loss |
|---|---|---:|---:|---:|
|180|down|164|0.487805|0.694341|
|180|range|865|0.515607|0.690470|
|180|up|181|0.497238|0.696376|
|180|high volatility|461|0.505423|0.691742|
|180|low volatility|560|0.491071|0.694265|
|180|middle volatility|189|0.571429|0.685137|
|300|down|128|0.546875|0.681078|
|300|range|575|0.533913|0.691186|
|300|up|110|0.463636|0.705763|
|300|high volatility|310|0.558065|0.688746|
|300|low volatility|386|0.507772|0.692795|
|300|middle volatility|117|0.504274|0.694988|

Regime groups overlap between trend and volatility dimensions. Results are descriptive and subject to selection bias; no regime is authorized for signal selection.

## Calibration experiment

For each test day, fit the base logistic model on outcomes resolved before the start of the preceding two calendar days. Fit separate logistic sigmoid calibration on base model logits during those two days, using nonoverlapping observations with outcomes resolved before the test day. Evaluate raw and calibrated forecasts on identical nonoverlapping non-tie test rows, maintaining separation across days. The raw model in this experiment uses a shorter training interval than the earlier regime benchmark.

| Horizon | n | Raw accuracy | Calibrated accuracy | Raw log loss | Calibrated log loss | Raw Brier | Calibrated Brier |
|---|---:|---:|---:|---:|---:|---:|---:|
|180|1210|0.506612|0.511570|0.692871|0.693786|0.249840|0.250317|
|300|813|0.512915|0.526445|0.697789|0.692551|0.252138|0.249686|

Neutral log loss = 0.693147. One 180s calibration fold had negative slope. Five-minute calibration is an exploratory lead only.

## Limits and next steps

No profitability claim. No new live model or regime filter. Research code and data remain local, and full dependency integration remains outstanding. Before promotion, freeze candidates, validate source/asset and settlement convention, collect genuinely unseen data, compare paired scores with dependence-aware uncertainty, and keep production untouched.
