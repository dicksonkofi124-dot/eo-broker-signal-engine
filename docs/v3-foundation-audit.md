# V3 foundation audit

Baseline: 9756e2ee5139ddb114eb1578e2463eb510737ae3. Scope: static review of README, ensemble_models.py and broker.py sample loading and shadow validation. No live services or credentials used.

## Findings and acceptance criteria

1. Critical: load_samples_for_ensemble queries id descending and returns the same order. Training assumes oldest-to-newest order, including recency weights and temporal holdout. Retrieve event timestamps and stable IDs; sort ascending, verify chronology and reject malformed records. Test reversed inputs and duplicate timestamps.
2. Critical: ensemble scaler fits all observations before temporal validation and calibration. Fit preprocessing inside each training fold using a pipeline. Verify held-out observations cannot affect training transforms.
3. Critical: retraining happens on a worker thread and changes model and scaler fields independently. Construct a complete candidate snapshot before publishing atomically; retain prior snapshot on failure. Test concurrent prediction and failed retraining.
4. High: fixed row gap is not a timestamp-aware purge. Exclude training labels whose resolution overlaps validation start. Test irregular tick intervals.
5. High: warmup reporting uses 400 while ensemble requires 450. Use one source of truth.
6. High: shadow outcome comparison uses exact float equality; README describes five-decimal ties. Unify resolution semantics and verify expiration timing.
7. High: strict ensemble gate already uses BREAKEVEN in source, contrary to older README language. Relaxed gate uses 50%. Validate documentation and paper-only gate semantics; do not infer profitability from accuracy.
8. High: shadow history is not explicitly attributed to model version in the inspected code. Add versioned prediction records before model promotion decisions.
9. Audit deployment documentation for exposed infrastructure identifiers; avoid publishing credentials. Do not rewrite history or rotate anything without separate authorization.

## Delivery sequence

- Establish offline regression tests for sample chronology, preprocessing isolation and atomic publication.
- Build deterministic timestamp-aware replay and independent validation before changing signal logic.
- Report calibration, coverage, uncertainty and paper outcomes, including ties and voids.
- Keep main, running service, existing data and other repositories unchanged. No live trading or provider access in tests. Do not deploy until reviewed.

This is an initial static audit, not a complete security assessment or verified performance report.
