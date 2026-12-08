# Exploratory research scripts

These four scripts are preserved from the historical experiments, with no private market data committed. Run from the repository root with the ML CI dependencies, using a directory containing gzip CSV tick files with ts_utc,price columns.

- python eo_tick_research.py /private/ticks (default horizons 300 and 900 seconds; call replay with explicit horizons for the five-horizon experiment)
- python eo_feature_ablation.py /private/ticks
- python eo_regime_research.py /private/ticks
- python eo_calibration_research.py /private/ticks

These historical scripts assume EUR/USD-like price range and five-decimal settlement, use the previously explored December 2–7 evaluation dates, and do not independently establish asset or settlement provenance. Invalid price timestamps do not always segment the feed. Do not use the scripts as live feed adapters or to certify holdout evidence. Their exact historical metrics may vary with dependencies. The production broker is not modified.
