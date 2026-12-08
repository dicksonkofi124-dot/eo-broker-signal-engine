# Offline multi-horizon replay baseline

Evaluation dates: 2026-12-02 through 2026-12-07 UTC. Archive is private and must not be committed. This is exploratory research, not a model promotion or deployment.

Validated ticks: 1,523,079 of 1,530,278. Replay rows across horizons: 55,773. Scored non-tie outcomes across horizons: 9,018 (not independent across horizons).

| Horizon (s) | Replay rows | Scored | Ties | Always up accuracy | Logistic accuracy | HGB accuracy | Logistic log loss | HGB log loss |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|30|11480|4379|974|0.49920|0.49989|0.49989|0.69557341|0.69563008|
|60|11445|2314|363|0.50951|0.49784|0.51124|0.69737420|0.69727175|
|180|11295|1210|119|0.51074|0.50909|0.51322|0.69187798|0.69234992|
|300|11145|813|65|0.52399|0.52645|0.49446|0.69156663|0.69895844|
|900|10408|302|14|0.53642|0.50000|0.47020|0.69778669|0.70884609|

Neutral probability baseline log loss: 0.69314718. No tested candidate reached the hypothetical 54.05% break-even directional accuracy at an 85% payout.

## Protocol and limitations

- Decision grid is 60 seconds for all horizons; this deliberately undersamples the 30-second horizon. Features use as-of ticks at five-second intervals with 1-, 5-, and 15-minute lookbacks.
- Train only on labels resolved strictly before each UTC evaluation day; select test entries strictly after the previous test resolution, including across day boundaries.
- Prices restricted to 1.00–1.18, gaps over 20 seconds and log-price jumps over 0.001 segment the feed; conflicting timestamps also cause segmentation. Rejected invalid-price timestamps are not independently segmented in this research version.
- Entry freshness <=5 seconds; exit is first tick at or after expiry, up to 10 seconds late. Five-decimal round-half-up settlement is an unverified research assumption.
- Fit StandardScaler + LogisticRegression(C=0.1,max_iter=300) and HistGradientBoostingClassifier(max_depth=3,max_iter=60,learning_rate=0.05,l2_regularization=2,random_state=42). Ties excluded from binary probability scoring.
- Runtime: numpy 2.3.5, pandas 2.2.3, scikit-learn 1.8.0. Not a production dependency verification.
- Same archive and previously explored dates; no untouched holdout. Cross-horizon counts cannot be pooled as independent evidence.
- Next: feature ablation on 180s and 300s, data quality and session verification, freeze protocol before collecting genuinely unseen evaluation data.
- No production changes or provider requests. Research script integration and integration tests remain separate outstanding work.
