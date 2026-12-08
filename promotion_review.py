"""Research-only promotion review. This module cannot activate a model."""
from model_registry import verify, utc

def review_blockers(candidate, evidence):
    """Return explicit blockers; even a clean review requires separate approval.

    Evidence is metadata supplied by the evaluator, not independently verified
    here. No statistical metric or operator flag can enable live execution.
    """
    verify(candidate)
    blockers = []
    if evidence.get("model_id") != candidate["model_id"]:
        blockers.append("model_id_mismatch")
    try:
        if utc(evidence["holdout_start"]) <= utc(candidate["training_end"]):
            blockers.append("holdout_overlaps_training")
        if utc(evidence["holdout_end"]) <= utc(evidence["holdout_start"]):
            blockers.append("invalid_holdout_interval")
    except (KeyError, TypeError, ValueError, AttributeError):
        blockers.append("invalid_holdout_timestamps")
    for key in ("protocol_frozen_before_holdout", "independent_review", "paired_baselines_verified",
                "dependence_aware_uncertainty_verified", "data_integrity_verified", "integration_tests_passed"):
        if evidence.get(key) is not True:
            blockers.append(key + "_missing")
    return tuple(blockers)

def promotion_review(candidate, evidence):
    blockers = review_blockers(candidate, evidence)
    return {"model_id": candidate["model_id"], "blockers": list(blockers),
            "ready_for_manual_review": not blockers, "deployment_authorized": False,
            "live_execution_authorized": False}
