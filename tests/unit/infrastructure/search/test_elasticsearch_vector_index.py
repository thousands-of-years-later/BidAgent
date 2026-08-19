from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from app.domain.product import (
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
    ProductStatus,
)
from app.domain.product_profile import ProductProfileVectorType
from app.domain.vector_index import ProductProfileVectorDocument, ProductVectorDocument
from app.infrastructure.search.elasticsearch_vector_index import (
    CATEGORY_INDEX_BODY,
    CATEGORY_VECTOR_INDEX_NAME,
    ElasticsearchVectorIndex,
    PRODUCT_PROFILE_INDEX_BODY,
    PRODUCT_PROFILE_VECTOR_INDEX_NAME,
    PRODUCT_PROFILE_VECTOR_WRITE_ALIAS,
    PRODUCT_VECTOR_READ_ALIAS,
    PRODUCT_VECTOR_INDEX_NAME,
    PRODUCT_VECTOR_WRITE_ALIAS,
)
from app.shared.constants import DEFAULT_EMBEDDING_DIMENSION
from app.shared.exceptions import VectorIndexContractError


NOW = datetime(2026, 8, 10, tzinfo=UTC)
VECTOR = tuple(0.01 for _ in range(DEFAULT_EMBEDDING_DIMENSION))


def _product_document(sequence_no: int = 1) -> ProductVectorDocument:
    product_id = uuid4()
    return ProductVectorDocument(
        document_id=f"product-semantic:{product_id}:{sequence_no}",
        product_id=product_id,
        category_id=None,
        source_document_id=uuid4(),
        product_name="心电图机",
        product_model="M1",
        product_status=ProductStatus.DONE,
        sequence_no=sequence_no,
        semantic_text="标题路径：技术参数\n\n正文：采样率 1000Hz",
        source_hash="a" * 64,
        source_refs=(
            ProductSourceReference(
                block_id="block-1",
                source_pointer="/pages/0/blocks/1",
                physical_page_number=1,
            ),
        ),
        generation=3,
        embedding=VECTOR,
    )


@pytest.mark.asyncio
async def test_ensure_indices_creates_strict_hybrid_ready_mappings() -> None:
    created: dict[str, dict[str, object]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(404, request=request)
        if request.method == "PUT":
            created[request.url.path] = json.loads(request.content)
            return httpx.Response(200, json={"acknowledged": True}, request=request)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://elasticsearch.test",
    ) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test",
            client=client,
            now=lambda: NOW,
        )
        await index.ensure_indices()

    assert f"/{CATEGORY_VECTOR_INDEX_NAME}" in created
    assert f"/{PRODUCT_PROFILE_VECTOR_INDEX_NAME}" in created
    product_mapping = created[f"/{PRODUCT_VECTOR_INDEX_NAME}"]
    assert product_mapping["mappings"]["dynamic"] == "strict"
    properties = product_mapping["mappings"]["properties"]
    assert properties["semantic_text"] == {
        "type": "text",
        "analyzer": "ik_max_word",
        "search_analyzer": "ik_smart",
    }
    assert properties["embedding"] == {
        "type": "dense_vector",
        "dims": DEFAULT_EMBEDDING_DIMENSION,
        "index": True,
        "similarity": "cosine",
        "index_options": {"type": "int8_hnsw"},
    }
    profile_properties = created[f"/{PRODUCT_PROFILE_VECTOR_INDEX_NAME}"][
        "mappings"
    ]["properties"]
    assert profile_properties["vector_type"] == {"type": "keyword"}
    assert profile_properties["has_content"] == {"type": "boolean"}


@pytest.mark.asyncio
async def test_hybrid_retrieve_filters_current_snapshot_and_merges_two_channels() -> None:
    product_id = uuid4()
    semantic = ProductSemanticText(
        id=uuid4(),
        product_id=product_id,
        sequence_no=1,
        semantic_text="正文：支持连续心电监测",
        source_refs=(
            ProductSourceReference(block_id="b1", source_pointer="/blocks/1"),
        ),
        es_document_id=f"product-semantic:{product_id}:1",
        embedding_status=ProductEmbeddingStatus.DONE,
        embedding_generation=3,
        embedded_at=NOW,
        created_at=NOW,
        updated_at=NOW,
    )
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/{PRODUCT_VECTOR_READ_ALIAS}/_search"
        body = json.loads(request.content)
        requests.append(body)
        if "query" in body:
            score = 1.5
        else:
            # cosine 原始值 0.8 在 Elasticsearch 中以 (1 + cosine) / 2 计分。
            score = 0.9
        return httpx.Response(
            200,
            json={
                "hits": {
                    "hits": [
                        {
                            "_id": semantic.es_document_id,
                            "_score": score,
                            "_source": {
                                "document_id": semantic.es_document_id,
                                "product_id": str(product_id),
                                "sequence_no": 1,
                                "semantic_text": semantic.semantic_text,
                                "source_hash": semantic.source_hash,
                                "generation": 3,
                            },
                        }
                    ]
                }
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test", client=client, max_retries=0
        )
        candidates = await index.hybrid_retrieve(
            product_id=product_id,
            expected_documents=(semantic,),
            bm25_query="功能",
            vector_query="该产品具备什么核心功能？",
            query_vector=VECTOR,
            top_k=10,
            vector_min_similarity=0.3,
        )

    assert len(requests) == 2
    assert requests[0]["size"] == 10
    assert requests[0]["query"]["bool"]["must"] == {
        "match": {"semantic_text": "功能"}
    }
    assert requests[1]["knn"]["similarity"] == 0.3
    assert len(candidates) == 1
    assert candidates[0].bm25_score == 1.5
    assert candidates[0].vector_similarity == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_product_profile_bulk_uses_dedicated_alias() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"errors": False, "items": [{"index": {"status": 201}}]},
            request=request,
        )

    product_id = uuid4()
    document = ProductProfileVectorDocument(
        document_id=f"product-profile:{product_id}:功能",
        product_id=product_id,
        source_document_id=uuid4(),
        product_name="监护仪",
        product_status=ProductStatus.DONE,
        vector_type=ProductProfileVectorType.功能,
        source_text="功能：\n连续监测心电",
        source_hash="e" * 64,
        has_content=True,
        generation=2,
        embedding=VECTOR,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test", client=client, max_retries=0
        )
        results = await index.upsert_product_profile_documents((document,))

    assert results[0].succeeded is True
    assert requests[0].url.path == f"/{PRODUCT_PROFILE_VECTOR_WRITE_ALIAS}/_bulk"
    assert PRODUCT_PROFILE_INDEX_BODY["mappings"]["dynamic"] == "strict"


@pytest.mark.asyncio
async def test_ensure_indices_rejects_existing_index_missing_required_alias() -> None:
    existing = deepcopy(CATEGORY_INDEX_BODY)
    existing["aliases"] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == f"/{CATEGORY_VECTOR_INDEX_NAME}":
            return httpx.Response(
                200,
                json={CATEGORY_VECTOR_INDEX_NAME: existing},
                request=request,
            )
        if request.method == "GET":
            return httpx.Response(404, request=request)
        if request.method == "PUT":
            return httpx.Response(200, json={"acknowledged": True}, request=request)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://elasticsearch.test",
    ) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test",
            client=client,
        )
        with pytest.raises(VectorIndexContractError, match="incompatible"):
            await index.ensure_indices()


@pytest.mark.asyncio
async def test_product_bulk_keeps_original_text_refs_and_external_generation() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"errors": False, "items": [{"index": {"status": 201}}]},
            request=request,
        )

    document = _product_document()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://elasticsearch.test",
    ) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test",
            client=client,
            now=lambda: NOW,
            max_retries=0,
        )
        results = await index.upsert_product_documents((document,))

    assert results[0].succeeded is True
    request = requests[0]
    assert request.url.path == f"/{PRODUCT_VECTOR_WRITE_ALIAS}/_bulk"
    assert request.url.params["refresh"] == "wait_for"
    lines = request.content.decode("utf-8").strip().splitlines()
    action = json.loads(lines[0])["index"]
    source = json.loads(lines[1])
    assert action == {
        "_id": document.document_id,
        "version": document.generation,
        "version_type": "external_gte",
    }
    assert source["semantic_text"] == document.semantic_text
    assert source["source_refs"][0]["block_id"] == "block-1"
    assert len(source["embedding"]) == DEFAULT_EMBEDDING_DIMENSION
    assert source["indexed_at"] == NOW.isoformat().replace("+00:00", "Z")


@pytest.mark.asyncio
async def test_bulk_returns_retryable_partial_failure_without_exposing_response() -> None:
    documents = (_product_document(1), _product_document(2))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "errors": True,
                "items": [
                    {"index": {"status": 200}},
                    {
                        "index": {
                            "status": 429,
                            "error": {"type": "es_rejected_execution_exception"},
                        }
                    },
                ],
            },
            request=request,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://elasticsearch.test",
    ) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test",
            client=client,
            max_retries=0,
        )
        results = await index.upsert_product_documents(documents)

    assert results[0].succeeded is True
    assert results[1].succeeded is False
    assert results[1].retryable is True
    assert results[1].error_code == "ELASTICSEARCH_429"
