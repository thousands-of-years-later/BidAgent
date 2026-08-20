from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from app.domain.category_profile import (
    CategoryEmbeddingMetadata,
    CategoryEmbeddingStatus,
    CategorySemantic,
    CategorySemanticAspect,
    CategoryProfile,
    CategoryStatus,
    CategoryVectorType,
    build_category_embedding_sources,
    build_category_vector_es_document_id,
)
from app.domain.product import ProductSourceReference, ProductStatus
from app.domain.product_profile import (
    ProductProfileEmbeddingMetadata,
    ProductProfileVectorType,
    build_product_profile_es_document_id,
)
from app.domain.vector_index import (
    CategoryVectorDocument,
    ProductProfileVectorDocument,
    ProductVectorDocument,
)
from app.infrastructure.search.elasticsearch_vector_index import (
    CATEGORY_VECTOR_READ_ALIAS,
    CATEGORY_VECTOR_WRITE_ALIAS,
    ElasticsearchVectorIndex,
    PRODUCT_VECTOR_READ_ALIAS,
    PRODUCT_VECTOR_WRITE_ALIAS,
    PRODUCT_PROFILE_VECTOR_READ_ALIAS,
    PRODUCT_PROFILE_VECTOR_WRITE_ALIAS,
)
from app.shared.config import get_settings
from app.shared.constants import DEFAULT_EMBEDDING_DIMENSION


ELASTICSEARCH_TEST_ENVIRONMENT_VARIABLE = "RUN_ELASTICSEARCH_TESTS"
ELASTICSEARCH_TEST_TIMEOUT_SECONDS = 30.0
ELASTICSEARCH_KNN_RESULT_COUNT = 1
ELASTICSEARCH_KNN_CANDIDATE_COUNT = 10
TEST_VECTOR_COMPONENT = 0.03125
TEST_TIMESTAMP = datetime(2026, 8, 10, tzinfo=UTC)


def _enabled() -> bool:
    return os.getenv(ELASTICSEARCH_TEST_ENVIRONMENT_VARIABLE) == "1"


def _category() -> CategoryProfile:
    return CategoryProfile(
        id=uuid4(),
        name="心电监护设备",
        category_level=1,
        definition="用于连续采集并显示患者心电信号",
        keywords=("心电监护",),
        search_boost_terms=("ECG",),
        status=CategoryStatus.DONE,
        semantics=(
            CategorySemantic(
                aspect=CategorySemanticAspect.功能,
                content="1.采集并显示 ECG 波形：完成波形采集与显示。",
            ),
            CategorySemantic(
                aspect=CategorySemanticAspect.用途,
                content="1.连续心电监测：持续观察患者心电。",
            ),
            CategorySemantic(
                aspect=CategorySemanticAspect.适用场景,
                content="1.重症监护室：用于重症监护。",
            ),
            CategorySemantic(
                aspect=CategorySemanticAspect.适用对象,
                content="1.患者：接受监护的人群。",
            ),
            CategorySemantic(
                aspect=CategorySemanticAspect.核心技术,
                content="1.十二导联技术：十二导联同步采集。",
            ),
        ),
        embedding_status=CategoryEmbeddingStatus.NOT_DONE,
        embedding_generation=1,
        created_at=TEST_TIMESTAMP,
        updated_at=TEST_TIMESTAMP,
    )


@pytest.mark.integration
@pytest.mark.skipif(not _enabled(), reason="requires configured Elasticsearch")
@pytest.mark.asyncio
async def test_category_documents_keep_six_original_sources_for_hybrid_retrieval() -> None:
    """验证类别六个语义面均以原文加向量的独立稳定文档落入 ES。"""
    settings = get_settings()
    category = _category()
    sources = build_category_embedding_sources(category.data)
    embedding = tuple(
        TEST_VECTOR_COMPONENT for _ in range(DEFAULT_EMBEDDING_DIMENSION)
    )
    documents = tuple(
        CategoryVectorDocument(
            document_id=build_category_vector_es_document_id(
                category.id,
                vector_type,
            ),
            category_id=category.id,
            category_level=category.category_level,
            category_status=category.status,
            category_name=category.name,
            keywords=category.keywords,
            search_boost_terms=category.search_boost_terms,
            vector_type=vector_type,
            source_text=sources[vector_type],
            source_hash=CategoryEmbeddingMetadata(
                vector_type=vector_type,
                source_text=sources[vector_type],
            ).source_hash,
            generation=category.embedding_generation,
            embedding=embedding,
        )
        for vector_type in CategoryVectorType
    )
    purpose_document = next(
        item for item in documents if item.vector_type is CategoryVectorType.用途
    )
    timeout = httpx.Timeout(ELASTICSEARCH_TEST_TIMEOUT_SECONDS)
    base_url = str(settings.elasticsearch_url).rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        index = ElasticsearchVectorIndex(base_url=base_url, client=client)
        await index.ensure_indices()
        try:
            write_results = await index.upsert_category_documents(documents)
            assert all(item.succeeded for item in write_results)

            source_response = await client.get(
                f"{base_url}/{CATEGORY_VECTOR_READ_ALIAS}/_doc/"
                f"{purpose_document.document_id}"
            )
            source_response.raise_for_status()
            source = source_response.json()["_source"]
            assert source["source_text"] == sources[CategoryVectorType.用途]
            assert source["source_hash"] == purpose_document.source_hash
            assert source["vector_type"] == CategoryVectorType.用途.value

            lexical_response = await client.post(
                f"{base_url}/{CATEGORY_VECTOR_READ_ALIAS}/_search",
                json={
                    "_source": ["document_id", "source_text"],
                    "query": {
                        "bool": {
                            "filter": {
                                "term": {
                                    "document_id": purpose_document.document_id
                                }
                            },
                            "must": {
                                "match": {"source_text": "连续心电监测"}
                            },
                        }
                    },
                },
            )
            lexical_response.raise_for_status()
            assert [
                item["_id"]
                for item in lexical_response.json()["hits"]["hits"]
            ] == [purpose_document.document_id]

            vector_response = await client.post(
                f"{base_url}/{CATEGORY_VECTOR_READ_ALIAS}/_search",
                json={
                    "_source": ["document_id", "source_text"],
                    "knn": {
                        "field": "embedding",
                        "query_vector": list(purpose_document.embedding),
                        "k": ELASTICSEARCH_KNN_RESULT_COUNT,
                        "num_candidates": ELASTICSEARCH_KNN_CANDIDATE_COUNT,
                        "filter": {
                            "term": {
                                "document_id": purpose_document.document_id
                            }
                        },
                    },
                },
            )
            vector_response.raise_for_status()
            assert [
                item["_id"] for item in vector_response.json()["hits"]["hits"]
            ] == [purpose_document.document_id]
        finally:
            for document in documents:
                await client.delete(
                    f"{base_url}/{CATEGORY_VECTOR_WRITE_ALIAS}/_doc/"
                    f"{document.document_id}",
                    params={"refresh": "true"},
                )


@pytest.mark.integration
@pytest.mark.skipif(not _enabled(), reason="requires configured Elasticsearch")
@pytest.mark.asyncio
async def test_product_document_supports_source_bm25_and_knn_retrieval() -> None:
    """验证同一 ES 文档同时保留原文、来源证据、全文字段和向量字段。"""
    settings = get_settings()
    product_id = uuid4()
    document_id = f"product-semantic:{product_id}:1"
    semantic_text = "标题路径：技术参数\n\n正文：采样率 1000Hz，支持心电遥测。"
    document = ProductVectorDocument(
        document_id=document_id,
        product_id=product_id,
        category_id=None,
        source_document_id=uuid4(),
        product_name="混合检索验收设备",
        product_model="E2E-1",
        product_status=ProductStatus.DONE,
        sequence_no=1,
        semantic_text=semantic_text,
        source_hash="f" * 64,
        source_refs=(
            ProductSourceReference(
                block_id="block-e2e-1",
                source_pointer="/pages/0/blocks/1",
                physical_page_number=1,
            ),
        ),
        generation=1,
        embedding=tuple(
            TEST_VECTOR_COMPONENT for _ in range(DEFAULT_EMBEDDING_DIMENSION)
        ),
    )
    timeout = httpx.Timeout(ELASTICSEARCH_TEST_TIMEOUT_SECONDS)
    base_url = str(settings.elasticsearch_url).rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        index = ElasticsearchVectorIndex(base_url=base_url, client=client)
        await index.ensure_indices()
        try:
            write_results = await index.upsert_product_documents((document,))
            assert write_results[0].succeeded is True

            # 直接读取 _source，证明写入的并非重组摘要，而是完全一致的语义原文和证据定位。
            source_response = await client.get(
                f"{base_url}/{PRODUCT_VECTOR_READ_ALIAS}/_doc/{document_id}"
            )
            source_response.raise_for_status()
            source = source_response.json()["_source"]
            assert source["semantic_text"] == semantic_text
            assert source["source_refs"] == document.model_dump(mode="json")[
                "source_refs"
            ]

            lexical_response = await client.post(
                f"{base_url}/{PRODUCT_VECTOR_READ_ALIAS}/_search",
                json={
                    "_source": ["document_id", "semantic_text"],
                    "query": {
                        "bool": {
                            "filter": {"term": {"document_id": document_id}},
                            "must": {"match": {"semantic_text": "采样率 心电遥测"}},
                        }
                    },
                },
            )
            lexical_response.raise_for_status()
            lexical_hits = lexical_response.json()["hits"]["hits"]
            assert [hit["_id"] for hit in lexical_hits] == [document_id]

            vector_response = await client.post(
                f"{base_url}/{PRODUCT_VECTOR_READ_ALIAS}/_search",
                json={
                    "_source": ["document_id", "semantic_text", "source_refs"],
                    "knn": {
                        "field": "embedding",
                        "query_vector": list(document.embedding),
                        "k": ELASTICSEARCH_KNN_RESULT_COUNT,
                        "num_candidates": ELASTICSEARCH_KNN_CANDIDATE_COUNT,
                        "filter": {"term": {"document_id": document_id}},
                    },
                },
            )
            vector_response.raise_for_status()
            vector_hits = vector_response.json()["hits"]["hits"]
            assert [hit["_id"] for hit in vector_hits] == [document_id]
            assert vector_hits[0]["_source"]["semantic_text"] == semantic_text
        finally:
            # 测试索引结构属于部署资产，仅删除本测试创建的确定性文档。
            await client.delete(
                f"{base_url}/{PRODUCT_VECTOR_WRITE_ALIAS}/_doc/{document_id}",
                params={"refresh": "true"},
            )


@pytest.mark.integration
@pytest.mark.skipif(not _enabled(), reason="requires configured Elasticsearch")
@pytest.mark.asyncio
async def test_product_profile_document_is_written_only_to_dedicated_index() -> None:
    """画像投影使用独立 alias，既不覆盖也不混入 Product 全文语义块索引。"""
    settings = get_settings()
    product_id = uuid4()
    vector_type = ProductProfileVectorType.功能
    document_id = build_product_profile_es_document_id(product_id, vector_type)
    source_text = "功能：连续监测患者多项生命体征。"
    metadata = ProductProfileEmbeddingMetadata(
        vector_type=vector_type,
        source_text=source_text,
        generation=1,
    )
    document = ProductProfileVectorDocument(
        document_id=document_id,
        product_id=product_id,
        category_id=None,
        source_document_id=uuid4(),
        product_name="多参数监护仪",
        product_model="PROFILE-ES-1",
        product_status=ProductStatus.NOT_DONE,
        vector_type=vector_type,
        source_text=source_text,
        source_hash=metadata.source_hash,
        has_content=True,
        generation=metadata.generation,
        embedding=tuple(
            TEST_VECTOR_COMPONENT for _ in range(DEFAULT_EMBEDDING_DIMENSION)
        ),
    )
    timeout = httpx.Timeout(ELASTICSEARCH_TEST_TIMEOUT_SECONDS)
    base_url = str(settings.elasticsearch_url).rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        index = ElasticsearchVectorIndex(base_url=base_url, client=client)
        await index.ensure_indices()
        try:
            write_results = await index.upsert_product_profile_documents((document,))
            assert write_results[0].succeeded is True

            profile_response = await client.get(
                f"{base_url}/{PRODUCT_PROFILE_VECTOR_READ_ALIAS}/_doc/{document_id}"
            )
            profile_response.raise_for_status()
            profile_source = profile_response.json()["_source"]
            assert profile_source["source_text"] == source_text
            assert profile_source["vector_type"] == vector_type.value
            assert profile_source["generation"] == metadata.generation
            assert profile_source["is_active"] is False

            full_text_response = await client.get(
                f"{base_url}/{PRODUCT_VECTOR_READ_ALIAS}/_doc/{document_id}"
            )
            assert full_text_response.status_code == httpx.codes.NOT_FOUND

            vector_response = await client.post(
                f"{base_url}/{PRODUCT_PROFILE_VECTOR_READ_ALIAS}/_search",
                json={
                    "_source": ["document_id", "source_text", "vector_type"],
                    "knn": {
                        "field": "embedding",
                        "query_vector": list(document.embedding),
                        "k": ELASTICSEARCH_KNN_RESULT_COUNT,
                        "num_candidates": ELASTICSEARCH_KNN_CANDIDATE_COUNT,
                        "filter": {"term": {"document_id": document_id}},
                    },
                },
            )
            vector_response.raise_for_status()
            assert [
                hit["_id"] for hit in vector_response.json()["hits"]["hits"]
            ] == [document_id]
        finally:
            await client.delete(
                f"{base_url}/{PRODUCT_PROFILE_VECTOR_WRITE_ALIAS}/_doc/{document_id}",
                params={"refresh": "true"},
            )
