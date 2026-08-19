from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.product import (
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
)
from app.domain.product_profile import (
    PRODUCT_PROFILE_UNKNOWN_CONTENT,
    ProductProfileAspect,
    ProductProfileFeatureData,
    ProductProfileVectorType,
    build_product_profile_es_document_id,
    build_product_profile_source_fingerprint,
    build_product_profile_sources,
)


NOW = datetime(2026, 8, 11, tzinfo=UTC)


def _semantic(sequence_no: int, text: str) -> ProductSemanticText:
    product_id = PRODUCT_ID
    return ProductSemanticText(
        id=uuid4(),
        product_id=product_id,
        sequence_no=sequence_no,
        semantic_text=text,
        source_refs=(
            ProductSourceReference(
                block_id=f"block-{sequence_no}",
                source_pointer=f"/blocks/{sequence_no}",
            ),
        ),
        es_document_id=f"product-semantic:{product_id}:{sequence_no}",
        embedding_status=ProductEmbeddingStatus.DONE,
        embedding_generation=sequence_no,
        embedded_at=NOW,
        created_at=NOW,
        updated_at=NOW,
    )


PRODUCT_ID = uuid4()


def test_profile_sources_have_five_fixed_aspects_and_deterministic_composite() -> None:
    features = tuple(
        ProductProfileFeatureData(
            aspect=aspect,
            content=(
                PRODUCT_PROFILE_UNKNOWN_CONTENT
                if aspect is ProductProfileAspect.适用对象
                else f"{aspect.value}画像"
            ),
            has_content=aspect is not ProductProfileAspect.适用对象,
            evidence_document_ids=(
                ()
                if aspect is ProductProfileAspect.适用对象
                else (f"product-semantic:{PRODUCT_ID}:1",)
            ),
        )
        for aspect in ProductProfileAspect
    )

    sources = build_product_profile_sources(features)

    assert tuple(sources) == tuple(ProductProfileVectorType)
    assert sources[ProductProfileVectorType.功能] == "功能：\n功能画像"
    assert sources[ProductProfileVectorType.适用对象] == "适用对象：\n文档未明确说明"
    assert sources[ProductProfileVectorType.综合画像] == (
        "{功能：\n功能画像\n\n"
        "用途：\n用途画像\n\n"
        "适用场景：\n适用场景画像\n\n"
        "适用对象：\n文档未明确说明\n\n"
        "核心技术：\n核心技术画像}"
    )


def test_profile_feature_unknown_and_evidence_contract_is_strict() -> None:
    with pytest.raises(ValueError, match="unknown profile feature"):
        ProductProfileFeatureData(
            aspect=ProductProfileAspect.功能,
            content=PRODUCT_PROFILE_UNKNOWN_CONTENT,
            has_content=False,
            evidence_document_ids=("product-semantic:x:1",),
        )
    with pytest.raises(ValueError, match="content profile feature"):
        ProductProfileFeatureData(
            aspect=ProductProfileAspect.功能,
            content="监测心电",
            has_content=True,
            evidence_document_ids=(),
        )


def test_profile_sources_reject_incomplete_or_duplicate_aspects() -> None:
    duplicate = ProductProfileFeatureData(
        aspect=ProductProfileAspect.功能,
        content="监测心电",
        has_content=True,
        evidence_document_ids=("product-semantic:x:1",),
    )
    with pytest.raises(ValueError, match="complete five aspects"):
        build_product_profile_sources((duplicate, duplicate))


def test_source_fingerprint_tracks_ordered_hash_and_generation() -> None:
    first = _semantic(1, "功能：监测心电")
    second = _semantic(2, "用途：辅助诊断")

    fingerprint = build_product_profile_source_fingerprint((second, first))

    assert fingerprint == build_product_profile_source_fingerprint((first, second))
    assert fingerprint != build_product_profile_source_fingerprint(
        (first, second.model_copy(update={"embedding_generation": 3}))
    )


def test_profile_es_document_id_is_stable_and_chinese_typed() -> None:
    assert build_product_profile_es_document_id(
        PRODUCT_ID, ProductProfileVectorType.核心技术
    ) == f"product-profile:{PRODUCT_ID}:核心技术"
