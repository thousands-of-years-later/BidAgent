from __future__ import annotations

from app.domain.category_profile import CategoryEmbeddingStatus
from app.infrastructure.db.models import category_profile as category_models
from app.infrastructure.db.models.category_profile import (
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


def test_category_feature_contains_vector_metadata_and_old_table_model_is_removed() -> None:
    feature_columns = set(ProductCategoryFeatureModel.__table__.columns.keys())
    feature_constraint_sql = "\n".join(
        str(constraint.sqltext)
        for constraint in ProductCategoryFeatureModel.__table__.constraints
        if constraint.__class__.__name__ == "CheckConstraint"
    )
    assert (
        "aspect IN ('功能', '用途', '适用场景', '适用对象', '核心技术', '综合画像')"
        in feature_constraint_sql
    )
    assert {
        "aspect",
        "content",
        "embedding_source_hash",
        "embedding_model_name",
        "embedding_dimension",
    }.issubset(feature_columns)
    assert "feature_type" not in feature_columns
    assert "feature_text" not in feature_columns
    assert "description" not in feature_columns
    assert "btrim(content) <> ''" in feature_constraint_sql
    assert "weight" not in feature_columns
    assert "weight IS NULL" not in feature_constraint_sql
    assert "embedding_source_hash IS NULL" in feature_constraint_sql
    assert "char_length(embedding_source_hash)" in feature_constraint_sql
    assert "embedding_model_name" in feature_constraint_sql
    assert "embedding_dimension" in feature_constraint_sql
    assert not hasattr(category_models, "ProductCategoryEmbeddingModel")
