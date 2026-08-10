from __future__ import annotations

from app.infrastructure.db.models.product import (
    ProductModel,
    ProductSemanticTextModel,
    ProductSpecificationModel,
)


def test_product_table_contains_only_confirmed_source_and_identity_fields() -> None:
    columns = set(ProductModel.__table__.columns.keys())

    assert {
        "scope_analysis_id",
        "model_scope_analysis_id",
        "metadata",
        "source_schema_version",
        "model_key",
        "manufacturer",
        "manufacturer_key",
        "brand",
        "aliases",
        "active_content_version_id",
    }.isdisjoint(columns)
    assert {"document_id", "source_object_key", "source_hash"}.issubset(columns)


def test_semantic_table_uses_one_semantic_kind_and_global_document_order() -> None:
    columns = set(ProductSemanticTextModel.__table__.columns.keys())

    assert {"semantic_key", "semantic_type", "metadata"}.isdisjoint(columns)
    assert "sequence_no" in columns
    assert {
        "embedding_generation",
        "embedding_lease_owner",
        "embedding_lease_until",
    }.issubset(columns)
    unique_columns = {
        tuple(constraint.columns.keys())
        for constraint in ProductSemanticTextModel.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("product_id", "sequence_no") in unique_columns


def test_specification_table_is_minimal_kv_with_conflict_evidence() -> None:
    columns = set(ProductSpecificationModel.__table__.columns.keys())

    assert {
        "group_name",
        "spec_key",
        "raw_value",
        "value_number",
        "unit",
        "sequence_no",
    }.isdisjoint(columns)
    assert {
        "product_id",
        "spec_name",
        "value_text",
        "value_json",
        "fact_status",
        "source_refs",
    }.issubset(columns)
