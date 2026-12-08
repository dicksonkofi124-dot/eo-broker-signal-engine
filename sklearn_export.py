"""Explicit exporter for the supported sklearn binary pipeline."""
from model_artifact import make_artifact

def export_logistic(pipeline, manifest):
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression
    from sklearn.utils.validation import check_is_fitted
    steps = [step for _, step in pipeline.steps]
    if len(steps) != 2 or type(steps[0]) is not StandardScaler or type(steps[1]) is not LogisticRegression:
        raise ValueError("Expected StandardScaler then LogisticRegression")
    scaler, model = steps
    check_is_fitted(scaler)
    check_is_fitted(model)
    if not scaler.with_mean or not scaler.with_std or list(model.classes_) != [0, 1]:
        raise ValueError("Unsupported scaling or class order")
    names = getattr(scaler, "feature_names_in_", None)
    if names is None or list(names) != manifest["features"]:
        raise ValueError("Named training columns must match manifest order")
    if model.coef_.shape != (1, len(names)) or model.intercept_.shape != (1,):
        raise ValueError("Unsupported coefficient shape")
    for key, value in manifest["parameters"].items():
        if key not in model.get_params() or model.get_params()[key] != value:
            raise ValueError("Manifest parameter mismatch")
    return make_artifact(manifest, coefficients=model.coef_[0].tolist(),
                         intercept=float(model.intercept_[0]), means=scaler.mean_.tolist(),
                         scales=scaler.scale_.tolist())
