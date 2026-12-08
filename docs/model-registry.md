# Offline model registry and review scaffold

The registry stores content-addressed JSON metadata only. It does not store fitted model weights, load pickle/joblib, alter broker.py, connect to any provider, or activate a candidate. Model identity includes source revision, training data digest, feature order, algorithm parameters, horizon and training cutoff.

The review helper checks that evidence is linked to the candidate and that the claimed holdout begins strictly after training. Review flags are assertions supplied by an evaluator, not proof. A clean review permits manual review only; deployment and live execution remain false in all cases.

Outstanding: safe artifact serialization and version compatibility, evaluator-generated signed or otherwise verifiable evidence, calibration and paired score comparisons, shadow inference, model rollback, independent holdout, and full integration testing. Keep manifests local and do not commit private archive data. No automatic promotion.
