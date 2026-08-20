from __future__ import annotations

from app.infrastructure.db.models.product_category_classification import (
    ProductCategoryClassificationAnalysisModel,
    ProductCategoryClassificationRunModel,
    ProductCategoryHumanReviewModel,
)


def _constraint_texts(model: type) -> tuple[str, ...]:
    return tuple(
        str(item.sqltext)
        for item in model.__table__.constraints
        if hasattr(item, "sqltext")
    )


def test_classification_models_enforce_decision_assignment_and_lease_contracts() -> None:
    analysis_constraints = _constraint_texts(ProductCategoryClassificationAnalysisModel)
    review_constraints = _constraint_texts(ProductCategoryHumanReviewModel)

    assert any("machine_decision" in value and "machine_category_id" in value for value in analysis_constraints)
    assert any("final_decision" in value and "final_category_id" in value for value in analysis_constraints)
    assert any("lease_owner" in value and "lease_until" in value for value in analysis_constraints)
    assert any("decision" in value and "category_id" in value for value in review_constraints)


def test_classification_run_uses_json_audit_snapshots_and_unique_run_number() -> None:
    run_table = ProductCategoryClassificationRunModel.__table__
    assert run_table.c.scores.type.__class__.__name__ == "JSONB"
    assert run_table.c.rag_evidence.type.__class__.__name__ == "JSONB"
    assert any(
        constraint.name == "uq_product_category_classification_runs_analysis_number"
        for constraint in run_table.constraints
    )
