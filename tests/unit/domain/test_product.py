from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.domain.product import (
    PRODUCT_NAME_MAX_LENGTH,
    PRODUCT_SOURCE_OBJECT_KEY_MAX_LENGTH,
    Product,
    ProductData,
    ProductEmbeddingStatus,
    ProductFactStatus,
    ProductKnowledgeData,
    ProductSemanticTextData,
    ProductSourceReference,
    ProductSpecificationData,
    ProductStatus,
)


SHA256_ZERO = "0" * 64


def _source_reference(block_id: str = "block-37") -> ProductSourceReference:
    return ProductSourceReference(
        block_id=block_id,
        source_pointer="/pages/4/blocks/2",
        physical_page_number=5,
        table_row=None,
        table_column=None,
    )


def test_product_accepts_single_product_without_model_and_normalizes_text() -> None:
    data = ProductData(
        document_id=uuid4(),
        name="  心电图机  ",
        model=None,
        source_object_key=" product-scope/document/document_ir-v2.0.json ",
        source_hash=SHA256_ZERO,
    )

    assert data.name == "心电图机"
    assert data.model is None
    assert data.source_object_key == "product-scope/document/document_ir-v2.0.json"
    assert "category_id" not in data.model_dump()
    assert "category_level" not in data.model_dump()


def test_persisted_product_accepts_only_a_complete_unclassified_category_pair() -> None:
    now = datetime(2026, 8, 11, tzinfo=UTC)
    payload: dict[str, object] = {
        "id": uuid4(),
        "category_id": None,
        "category_level": None,
        "document_id": uuid4(),
        "name": "心电图机",
        "model": None,
        "source_object_key": "product-scope/document/document_ir-v2.0.json",
        "source_hash": SHA256_ZERO,
        "embedding_status": ProductEmbeddingStatus.NOT_DONE,
        "status": ProductStatus.NOT_DONE,
        "created_at": now,
        "updated_at": now,
    }

    product = Product.model_validate(payload)

    assert product.category_id is None
    assert product.category_level is None

    for partial in (
        {**payload, "category_id": uuid4()},
        {**payload, "category_level": 1},
    ):
        with pytest.raises(ValidationError):
            Product.model_validate(partial)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", " "),
        ("name", "产" * (PRODUCT_NAME_MAX_LENGTH + 1)),
        ("model", " "),
        ("source_object_key", "x" * (PRODUCT_SOURCE_OBJECT_KEY_MAX_LENGTH + 1)),
        ("source_hash", "not-a-sha256"),
    ],
)
def test_product_rejects_invalid_identity_or_source(field: str, value: str) -> None:
    payload: dict[str, object] = {
        "document_id": uuid4(),
        "name": "心电图机",
        "model": None,
        "source_object_key": "product-scope/document/document_ir-v2.0.json",
        "source_hash": SHA256_ZERO,
    }
    payload[field] = value

    with pytest.raises(ValidationError):
        ProductData.model_validate(payload)


def test_semantic_sequence_accepts_a_positive_product_local_position() -> None:
    semantic = ProductSemanticTextData(
        sequence_no=37,
        semantic_text="  支持十二导联同步采集。  ",
        source_refs=(_source_reference(),),
    )

    assert semantic.sequence_no == 37
    assert semantic.semantic_text == "支持十二导联同步采集。"
    assert semantic.source_hash == hashlib.sha256(
        "支持十二导联同步采集。".encode("utf-8")
    ).hexdigest()


def test_semantic_text_rejects_empty_text_duplicate_sources_and_invalid_order() -> None:
    with pytest.raises(ValidationError):
        ProductSemanticTextData(
            sequence_no=0,
            semantic_text=" ",
            source_refs=(_source_reference(), _source_reference()),
        )

    with pytest.raises(ValidationError):
        ProductSemanticTextData(
            sequence_no=1,
            semantic_text="有效内容",
            source_refs=(_source_reference(), _source_reference()),
        )


def test_specification_saves_one_kv_and_preserves_conflict_evidence() -> None:
    specification = ProductSpecificationData(
        spec_name=" 防护等级 ",
        value_text="IPX1",
        fact_status=ProductFactStatus.CONFLICT,
        source_refs=(_source_reference("table-cell-a"),),
    )

    assert specification.spec_name == "防护等级"
    assert specification.value_text == "IPX1"
    assert specification.fact_status is ProductFactStatus.CONFLICT


def test_specification_requires_a_value_and_source_evidence() -> None:
    with pytest.raises(ValidationError):
        ProductSpecificationData(
            spec_name="采样率",
            source_refs=(_source_reference(),),
        )

    with pytest.raises(ValidationError):
        ProductSpecificationData(
            spec_name="采样率",
            value_json={"minimum": 1000},
            source_refs=(),
        )


def test_product_knowledge_requires_semantics_and_orders_product_local_sequences() -> None:
    product_id = uuid4()
    knowledge = ProductKnowledgeData(
        product_id=product_id,
        semantic_texts=(
            ProductSemanticTextData(
                sequence_no=2,
                semantic_text="第二块",
                source_refs=(_source_reference("block-2"),),
            ),
            ProductSemanticTextData(
                sequence_no=1,
                semantic_text="第一块",
                source_refs=(_source_reference("block-1"),),
            ),
        ),
    )

    assert knowledge.product_id == product_id
    assert [item.sequence_no for item in knowledge.semantic_texts] == [1, 2]
    assert knowledge.specifications == ()


def test_product_knowledge_rejects_empty_or_non_contiguous_semantic_sequences() -> None:
    with pytest.raises(ValidationError):
        ProductKnowledgeData(product_id=uuid4(), semantic_texts=())

    with pytest.raises(ValidationError):
        ProductKnowledgeData(
            product_id=uuid4(),
            semantic_texts=(
                ProductSemanticTextData(
                    sequence_no=1,
                    semantic_text="第一块",
                    source_refs=(_source_reference("block-1"),),
                ),
                ProductSemanticTextData(
                    sequence_no=3,
                    semantic_text="第三块",
                    source_refs=(_source_reference("block-3"),),
                ),
            ),
        )
