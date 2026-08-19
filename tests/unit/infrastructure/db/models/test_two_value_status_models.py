from __future__ import annotations

from app.infrastructure.db.models.category_profile import ProductCategoryModel
from app.infrastructure.db.models.product import ProductModel, ProductSemanticTextModel


def _check_constraint_sql(model: type[object]) -> str:
    return "\n".join(
        str(constraint.sqltext)
        for constraint in model.__table__.constraints  # type: ignore[attr-defined]
        if constraint.__class__.__name__ == "CheckConstraint"
    )


def test_category_statuses_and_failure_evidence_use_the_two_value_contract() -> None:
    """类别永久失败必须保留错误证据，同时状态字段仅保留两种取值。"""
    columns = set(ProductCategoryModel.__table__.columns.keys())
    constraint_sql = _check_constraint_sql(ProductCategoryModel)

    assert "embedding_error_code" in columns
    assert "status IN ('DONE', 'NOT_DONE')" in constraint_sql
    assert "embedding_status IN ('DONE', 'NOT_DONE')" in constraint_sql
    assert "embedding_status = 'DONE' AND embedding_error_code IS NULL" in constraint_sql


def test_product_and_semantic_embedding_states_use_two_values_and_isolate_failures() -> None:
    """产品聚合和语义块均以两值呈现，语义块用错误码阻止永久失败重复领取。"""
    product_constraint_sql = _check_constraint_sql(ProductModel)
    semantic_constraint_sql = _check_constraint_sql(ProductSemanticTextModel)

    assert "status IN ('DONE', 'NOT_DONE')" in product_constraint_sql
    assert "embedding_status IN ('DONE', 'NOT_DONE')" in product_constraint_sql
    assert "embedding_status IN ('DONE', 'NOT_DONE')" in semantic_constraint_sql
    assert "embedding_status = 'NOT_DONE' AND error_code IS NULL" in semantic_constraint_sql
    assert "embedding_status = 'NOT_DONE' AND error_code IS NOT NULL" in semantic_constraint_sql
