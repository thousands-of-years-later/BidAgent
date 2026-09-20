from __future__ import annotations

from app.infrastructure.db.models.bid_device_product_compliance import (
    BidDeviceProductComplianceAnalysisModel,
    BidDeviceProductComplianceReviewModel,
    BidDeviceProductComplianceRunModel,
    BidDeviceProductComplianceStepModel,
    BidDeviceProductRequirementResultModel,
    BidDeviceProductTaskModel,
)


def test_compliance_persistence_has_current_state_and_immutable_audit_tables() -> None:
    assert BidDeviceProductComplianceAnalysisModel.__tablename__ == (
        "bid_device_product_compliance_analyses"
    )
    assert BidDeviceProductTaskModel.__tablename__ == "bid_device_product_tasks"
    assert BidDeviceProductComplianceRunModel.__tablename__ == (
        "bid_device_product_compliance_runs"
    )
    assert BidDeviceProductRequirementResultModel.__tablename__ == (
        "bid_device_product_requirement_results"
    )
    assert BidDeviceProductComplianceStepModel.__tablename__ == (
        "bid_device_product_compliance_steps"
    )
    assert BidDeviceProductComplianceReviewModel.__tablename__ == (
        "bid_device_product_compliance_reviews"
    )


def test_product_task_claim_index_starts_with_status_and_lease() -> None:
    indexes = {item.name: item for item in BidDeviceProductTaskModel.__table__.indexes}
    claim = indexes["ix_bid_device_product_tasks_claim"]

    assert tuple(column.name for column in claim.columns)[:2] == (
        "status",
        "lease_until",
    )

