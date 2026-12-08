# Offline shadow journal

Local SQLite records model-attributed forecasts and one outcome per asset/window. It refuses duplicates, inconsistent entry prices, late insertion after resolution and invalid expiry. Paired extraction uses strictly nonoverlapping windows and separately counts selected ties and skipped overlaps. Prices are compared exactly as provided; callers must supply verified settlement-normalized prices. The journal is not connected to the production feed, not tamper-evident, and accepts caller timestamps rather than proving real-time capture. Use a single writer in a private local directory. Never claim this is independent live shadow evidence.

shadow_report.py emits JSON metrics for two pinned artifact hashes; the current CLI opens the journal with normal SQLite access and may initialize schema. It is not a read-only web dashboard. No signals, orders, provider calls or production changes.

Remaining release blockers: reproducible historical script integration, verified market feed and settlement convention, frozen candidate artifacts, untouched holdout, live shadow adapter, lifecycle/rollback integration, ARM64 validation and separate deployment approval.
