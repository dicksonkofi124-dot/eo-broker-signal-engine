# Research lifecycle and release gates

Local SQLite selection history supports compare-and-set research pointers and rollback to a previously recorded artifact. It validates the supplied artifact but does not store it or authenticate the operator. It is intentionally disconnected from production broker configuration. No auto-promotion, trading, deployment, or automatic live rollback.

Before release: consolidate reproducible replay, train and freeze actual candidates, verify asset/settlement/feed, collect independent holdout under a preregistered protocol, verify full integration on target ARM64, authorize a read-only shadow adapter and separately authorize any production change. Current tests are offline. Historical research is exploratory.