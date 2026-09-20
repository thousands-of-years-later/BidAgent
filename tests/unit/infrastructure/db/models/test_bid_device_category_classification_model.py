from __future__ import annotations

from app.infrastructure.db.models.bid_device_category_classification import (
    BidDeviceCategoryClassificationAnalysisModel,
    BidDeviceCategoryClassificationRunModel,
    BidDeviceCategoryHumanReviewModel,
)


def test_device_category_models_expose_one_current_analysis_and_audit_children() -> None:
    analysis = BidDeviceCategoryClassificationAnalysisModel.__table__
    run = BidDeviceCategoryClassificationRunModel.__table__
    review = BidDeviceCategoryHumanReviewModel.__table__

    assert "uq_bid_device_category_device" in {
        constraint.name for constraint in analysis.constraints
    }
    assert "uq_bid_device_category_runs_analysis_number" in {
        constraint.name for constraint in run.constraints
    }
    assert run.c.run_data.nullable is False
    assert review.c.analysis_id.nullable is False
    assert {foreign_key.target_fullname for foreign_key in analysis.foreign_keys} == {
        "bid_tender_devices.id",
        "product_categories.id",
    }
