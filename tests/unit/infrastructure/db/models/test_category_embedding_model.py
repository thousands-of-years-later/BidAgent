from __future__ import annotations

from app.domain.category_profile import CategoryEmbeddingStatus
from app.infrastructure.db.models.category_profile import ProductCategoryModel


def test_category_table_supports_generation_lease_and_not_applicable_status() -> None:
    columns = set(ProductCategoryModel.__table__.columns.keys())

    assert {
        "embedding_generation",
        "embedding_lease_owner",
        "embedding_lease_until",
    }.issubset(columns)
    assert CategoryEmbeddingStatus.NOT_APPLICABLE.value == "NOT_APPLICABLE"
    constraint_sql = "\n".join(
        str(constraint.sqltext)
        for constraint in ProductCategoryModel.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    )
    assert "embedding_generation >= 1" in constraint_sql
    assert "embedding_lease_owner IS NULL" in constraint_sql
