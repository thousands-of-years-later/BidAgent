from __future__ import annotations

from app.domain.category_profile import CategoryEmbeddingStatus
from app.infrastructure.db.models.category_profile import (
    ProductCategoryEmbeddingModel,
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)


def test_category_table_supports_generation_lease_and_two_value_embedding_status() -> None:
    columns = set(ProductCategoryModel.__table__.columns.keys())

    assert "examples" not in columns
    assert {
        "embedding_generation",
        "embedding_lease_owner",
        "embedding_lease_until",
    }.issubset(columns)
    assert tuple(item.value for item in CategoryEmbeddingStatus) == ("DONE", "NOT_DONE")
    constraint_sql = "\n".join(
        str(constraint.sqltext)
        for constraint in ProductCategoryModel.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    )
    assert "embedding_generation >= 1" in constraint_sql
    assert "embedding_lease_owner IS NULL" in constraint_sql
    assert "jsonb_typeof(examples)" not in constraint_sql


def test_category_feature_and_vector_constraints_only_allow_chinese_types() -> None:
    feature_columns = set(ProductCategoryFeatureModel.__table__.columns.keys())
    feature_constraint_sql = "\n".join(
        str(constraint.sqltext)
        for constraint in ProductCategoryFeatureModel.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    )
    vector_constraint_sql = "\n".join(
        str(constraint.sqltext)
        for constraint in ProductCategoryEmbeddingModel.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    )

    assert "feature_type IN ('用途', '适用场景', '适用对象', '功能', '核心技术')" in feature_constraint_sql
    assert "weight" not in feature_columns
    assert "weight IS NULL" not in feature_constraint_sql
    assert "vector_type IN ('用途', '适用场景', '适用对象', '功能', '核心技术', '综合画像')" in vector_constraint_sql
