from __future__ import annotations

from app.infrastructure.db.models.product_profile import (
    ProductProfileEmbeddingModel,
    ProductProfileFeatureModel,
    ProductProfileModel,
)


def test_product_profile_tables_keep_current_snapshot_and_no_vector_payload() -> None:
    profile_columns = set(ProductProfileModel.__table__.columns.keys())
    feature_columns = set(ProductProfileFeatureModel.__table__.columns.keys())
    embedding_columns = set(ProductProfileEmbeddingModel.__table__.columns.keys())

    assert {
        "product_id",
        "status",
        "generation",
        "source_fingerprint",
        "comprehensive_text",
        "lease_owner",
        "lease_until",
    }.issubset(profile_columns)
    assert {
        "profile_id",
        "aspect",
        "content",
        "has_content",
        "evidence_document_ids",
        "retrieval_evidence",
    }.issubset(feature_columns)
    assert {
        "profile_id",
        "vector_type",
        "source_text",
        "source_hash",
        "model_name",
        "dimension",
        "generation",
    }.issubset(embedding_columns)
    assert "embedding" not in embedding_columns


def test_product_profile_tables_enforce_unique_product_aspects_and_vectors() -> None:
    profile_uniques = {
        tuple(item.columns.keys())
        for item in ProductProfileModel.__table__.constraints
        if item.__class__.__name__ == "UniqueConstraint"
    }
    feature_uniques = {
        tuple(item.columns.keys())
        for item in ProductProfileFeatureModel.__table__.constraints
        if item.__class__.__name__ == "UniqueConstraint"
    }
    embedding_uniques = {
        tuple(item.columns.keys())
        for item in ProductProfileEmbeddingModel.__table__.constraints
        if item.__class__.__name__ == "UniqueConstraint"
    }

    assert ("product_id",) in profile_uniques
    assert ("profile_id", "aspect") in feature_uniques
    assert ("profile_id", "vector_type") in embedding_uniques
