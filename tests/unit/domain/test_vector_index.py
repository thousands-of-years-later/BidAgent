from __future__ import annotations

import math
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.domain.category_profile import CategoryStatus, CategoryVectorType
from app.domain.product import ProductSourceReference, ProductStatus
from app.domain.vector_index import (
    CategoryVectorDocument,
    ProductVectorDocument,
)
from app.shared.constants import DEFAULT_EMBEDDING_DIMENSION


VECTOR = tuple(0.01 for _ in range(DEFAULT_EMBEDDING_DIMENSION))


def test_category_vector_document_keeps_exact_source_for_lexical_search() -> None:
    category_id = uuid4()
    document = CategoryVectorDocument(
        document_id=f"category-vector:{category_id}:IDENTITY",
        category_id=category_id,
        parent_id=None,
        category_level=1,
        category_status=CategoryStatus.ACTIVE,
        category_name="心电监护设备",
        keywords=("ECG", "心电"),
        search_boost_terms=("连续监护",),
        vector_type=CategoryVectorType.IDENTITY,
        source_text="类别名称：心电监护设备\n类别定义：保留换行的原文",
        source_hash="a" * 64,
        generation=3,
        embedding=VECTOR,
    )

    assert document.source_text.endswith("保留换行的原文")
    assert document.embedding == VECTOR
    assert document.is_active is True


def test_product_vector_document_keeps_source_references() -> None:
    product_id = uuid4()
    document = ProductVectorDocument(
        document_id=f"product-semantic:{product_id}:1",
        product_id=product_id,
        category_id=uuid4(),
        source_document_id=uuid4(),
        product_name="心电图机",
        product_model="M1",
        product_status=ProductStatus.ACTIVE,
        sequence_no=1,
        semantic_text="标题路径：参数\n\n正文：采样率 1000Hz",
        source_hash="b" * 64,
        source_refs=(
            ProductSourceReference(
                block_id="block-1",
                source_pointer="/pages/0/blocks/1",
                physical_page_number=1,
            ),
        ),
        generation=1,
        embedding=VECTOR,
    )

    assert document.semantic_text.startswith("标题路径")
    assert document.source_refs[0].block_id == "block-1"


@pytest.mark.parametrize(
    "embedding",
    (
        VECTOR[:-1],
        (*VECTOR[:-1], math.inf),
    ),
)
def test_vector_documents_reject_wrong_dimension_or_non_finite_values(
    embedding: tuple[float, ...],
) -> None:
    with pytest.raises(ValidationError):
        CategoryVectorDocument(
            document_id="category-vector:test:IDENTITY",
            category_id=uuid4(),
            category_level=1,
            category_status=CategoryStatus.ACTIVE,
            category_name="类别",
            vector_type=CategoryVectorType.IDENTITY,
            source_text="原文",
            source_hash="c" * 64,
            generation=1,
            embedding=embedding,
        )
