from __future__ import annotations

import json
from decimal import Decimal
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest

from app.domain.product_category_classification import (
    ClassificationCategoryVectorReference,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryVectorReference,
)
from app.domain.category_profile import CategorySemanticAspect
from app.domain.product_profile import (
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
    ProductProfileVectorType,
    build_product_profile_es_document_id,
)
from app.domain.product import (
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
)
from app.infrastructure.search.elasticsearch_vector_index import (
    CATEGORY_VECTOR_READ_ALIAS,
    PRODUCT_PROFILE_VECTOR_READ_ALIAS,
    ElasticsearchVectorIndex,
    PRODUCT_VECTOR_WRITE_ALIAS,
    PRODUCT_PROFILE_VECTOR_WRITE_ALIAS,
)
from app.shared.constants import DEFAULT_EMBEDDING_DIMENSION, DEFAULT_EMBEDDING_MODEL
from app.shared.exceptions import VectorIndexResponseError


VECTOR = tuple(0.01 for _ in range(DEFAULT_EMBEDDING_DIMENSION))
PRODUCT_ID = UUID(int=100)
CATEGORY_IDS = tuple(UUID(int=index) for index in range(1, 8))


def _profile_metadata() -> tuple[ProductProfileEmbeddingMetadata, ...]:
    return tuple(
        ProductProfileEmbeddingMetadata(
            vector_type=ProductProfileVectorType(aspect.value),
            source_text=f"{aspect.value}：\n画像",
            generation=3,
        )
        for aspect in ProductProfileAspect
    )


def _category_refs() -> tuple[ClassificationCategoryVectorReference, ...]:
    return tuple(
        ClassificationCategoryVectorReference(
            category_id=category_id,
            category_name=f"类别{category_index + 1}",
            category_level=1,
            aspect=aspect,
            document_id=f"category-vector:{category_id}:{aspect.value}",
            source_hash=f"{category_index + 1:x}" * 64,
            generation=2,
            model_name=DEFAULT_EMBEDDING_MODEL,
            dimension=DEFAULT_EMBEDDING_DIMENSION,
        )
        for category_index, category_id in enumerate(CATEGORY_IDS)
        for aspect in ProductProfileAspect
    )


@pytest.mark.asyncio
async def test_load_product_profile_vectors_validates_current_five_document_snapshot() -> None:
    metadata = _profile_metadata()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/{PRODUCT_PROFILE_VECTOR_READ_ALIAS}/_mget"
        body = json.loads(request.content)
        assert len(body["ids"]) == 5
        docs = []
        by_id = {
            build_product_profile_es_document_id(PRODUCT_ID, item.vector_type): item
            for item in metadata
        }
        for document_id in body["ids"]:
            item = by_id[document_id]
            docs.append(
                {
                    "_id": document_id,
                    "found": True,
                    "_source": {
                        "document_id": document_id,
                        "product_id": str(PRODUCT_ID),
                        "vector_type": item.vector_type.value,
                        "source_hash": item.source_hash,
                        "model_name": item.model_name,
                        "dimension": item.dimension,
                        "generation": item.generation,
                        "has_content": True,
                        "embedding": list(VECTOR),
                    },
                }
            )
        return httpx.Response(200, json={"docs": docs}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test", client=client, max_retries=0
        )
        vectors = await index.load_product_profile_vectors(
            product_id=PRODUCT_ID,
            expected_embeddings=metadata,
        )

    assert set(vectors) == set(ProductProfileAspect)
    assert vectors[ProductProfileAspect.功能] == VECTOR


@pytest.mark.asyncio
async def test_category_retrieval_uses_five_same_aspect_knn_queries_and_raw_cosine() -> None:
    references = _category_refs()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/{CATEGORY_VECTOR_READ_ALIAS}/_msearch"
        lines = request.content.decode("utf-8").strip().splitlines()
        assert len(lines) == 10
        bodies = [json.loads(lines[index]) for index in range(1, 10, 2)]
        responses = []
        for aspect, body in zip(ProductProfileAspect, bodies, strict=True):
            assert body["size"] == 7
            assert body["knn"]["k"] == 7
            filters = body["knn"]["filter"]["bool"]["filter"]
            assert {"term": {"vector_type": aspect.value}} in filters
            hits = []
            for category_index, category_id in enumerate(CATEGORY_IDS):
                reference = next(
                    item
                    for item in references
                    if item.category_id == category_id and item.aspect is aspect
                )
                raw_cosine = 0.8 - (category_index * 0.1)
                hits.append(
                    {
                        "_id": reference.document_id,
                        "_score": (1 + raw_cosine) / 2,
                        "_source": {
                            "document_id": reference.document_id,
                            "category_id": str(category_id),
                            "category_name": reference.category_name,
                            "category_level": 1,
                            "vector_type": aspect.value,
                            "source_hash": reference.source_hash,
                            "model_name": reference.model_name,
                            "dimension": reference.dimension,
                            "generation": reference.generation,
                            "is_active": True,
                        },
                    }
                )
            responses.append({"hits": {"hits": hits}})
        return httpx.Response(200, json={"responses": responses}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test", client=client, max_retries=0
        )
        similarities = await index.retrieve_category_similarities(
            query_vectors={aspect: VECTOR for aspect in ProductProfileAspect},
            expected_vectors=references,
        )

    assert len(similarities) == 35
    assert similarities[0].cosine_similarity == Decimal("0.8")


@pytest.mark.asyncio
async def test_category_retrieval_rejects_incomplete_or_stale_hits() -> None:
    references = _category_refs()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"responses": [{"hits": {"hits": []}} for _ in range(5)]},
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test", client=client, max_retries=0
        )
        with pytest.raises(VectorIndexResponseError, match="complete"):
            await index.retrieve_category_similarities(
                query_vectors={aspect: VECTOR for aspect in ProductProfileAspect},
                expected_vectors=references,
            )


@pytest.mark.asyncio
async def test_bid_device_category_retrieval_queries_only_present_same_aspects() -> None:
    present_aspects = (
        CategorySemanticAspect.功能,
        CategorySemanticAspect.核心技术,
    )
    references = tuple(
        BidDeviceCategoryVectorReference(
            category_id=category_id,
            category_name=f"类别{category_index + 1}",
            aspect=aspect,
            source_hash=f"{category_index + 1:x}" * 64,
            generation=2,
        )
        for category_index, category_id in enumerate(CATEGORY_IDS)
        for aspect in present_aspects
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/{CATEGORY_VECTOR_READ_ALIAS}/_msearch"
        lines = request.content.decode("utf-8").strip().splitlines()
        assert len(lines) == 4
        bodies = [json.loads(lines[index]) for index in range(1, 4, 2)]
        responses = []
        for aspect, body in zip(present_aspects, bodies, strict=True):
            filters = body["knn"]["filter"]["bool"]["filter"]
            assert {"term": {"vector_type": aspect.value}} in filters
            hits = []
            for reference in (
                item for item in references if item.aspect is aspect
            ):
                document_id = (
                    f"category-vector:{reference.category_id}:{aspect.value}"
                )
                hits.append(
                    {
                        "_id": document_id,
                        "_score": 0.9,
                        "_source": {
                            "document_id": document_id,
                            "category_id": str(reference.category_id),
                            "category_name": reference.category_name,
                            "vector_type": aspect.value,
                            "source_hash": reference.source_hash,
                            "model_name": reference.model_name,
                            "dimension": reference.dimension,
                            "generation": reference.generation,
                            "is_active": True,
                        },
                    }
                )
            responses.append({"hits": {"hits": hits}})
        return httpx.Response(200, json={"responses": responses}, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(
            base_url="http://elasticsearch.test", client=client, max_retries=0
        )
        similarities = await index.retrieve_bid_device_category_similarities(
            query_vectors={aspect: VECTOR for aspect in present_aspects},
            expected_vectors=references,
        )

    assert len(similarities) == 14
    assert {item.aspect for item in similarities} == set(present_aspects)


@pytest.mark.asyncio
async def test_category_projection_updates_only_exact_hash_and_generation_snapshots() -> None:
    semantic = ProductSemanticText(
        id=UUID(int=500), product_id=PRODUCT_ID, sequence_no=1,
        semantic_text="产品原文", source_refs=(ProductSourceReference(block_id="b1", source_pointer="/1"),),
        es_document_id=f"product-semantic:{PRODUCT_ID}:1",
        embedding_status=ProductEmbeddingStatus.DONE, embedding_generation=2,
        created_at=datetime(2026, 8, 20, tzinfo=UTC),
        updated_at=datetime(2026, 8, 20, tzinfo=UTC),
    )
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        snapshots = body["script"]["params"]["snapshots"]
        assert body["script"]["params"]["product_id"] == str(PRODUCT_ID)
        assert body["script"]["params"]["category_id"] == str(CATEGORY_IDS[0])
        return httpx.Response(
            200,
            json={"total": len(snapshots), "updated": len(snapshots), "version_conflicts": 0, "failures": []},
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        index = ElasticsearchVectorIndex(base_url="http://elasticsearch.test", client=client, max_retries=0)
        await index.sync_product_category_projection(
            product_id=PRODUCT_ID,
            category_id=CATEGORY_IDS[0],
            semantic_texts=(semantic,),
            profile_embeddings=_profile_metadata(),
        )

    assert requests[0].url.path == f"/{PRODUCT_VECTOR_WRITE_ALIAS}/_update_by_query"
    assert requests[1].url.path == f"/{PRODUCT_PROFILE_VECTOR_WRITE_ALIAS}/_update_by_query"
