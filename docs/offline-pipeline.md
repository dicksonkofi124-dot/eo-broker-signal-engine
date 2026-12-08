# Offline pipeline

Run from the repository root in a private environment with the pinned ML CI dependencies. Use a new output directory outside the repository. Example:

    python offline_pipeline.py --ticks /private/ticks --output /private/eo-run --source-commit "$(git rev-parse HEAD)" --cutoff 2026-12-02T00:00:00Z --horizon 300
    python research_dashboard.py /private/eo-run/report.json /private/eo-run/dashboard.html

Two fixed logistic configurations (all features and without time/activity) are compared on strictly spaced historical outcomes after the cutoff. Model identity includes a digest of the training table. The supplied source revision is not independently attested. No live adapter, calibration export, asset verification, settlement verification or independent holdout certification. The replay engine retains historical assumptions; no signals or orders. HTML is local and static. Keep private inputs, outputs, and artifacts out of Git. Before real shadow operation, verify feed identity, settlement, timestamps, target architecture, and separate deployment authorization.