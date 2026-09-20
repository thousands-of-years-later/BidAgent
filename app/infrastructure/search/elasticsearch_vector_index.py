from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any
from uuid import UUID

import httpx

from app.domain.category_profile import (
    CategoryProfile,
    CategorySemanticAspect,
    CategoryVectorType,
    build_category_vector_es_document_id,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAspectSimilarity,
    BidDeviceCategoryVectorReference,
)
from app.domain.product import ProductSemanticText
from app.domain.product_profile import ProductSemanticCandidate
from app.domain.product_category_classification import (
    CategoryAspectSimilarity,
    ClassificationCategoryVectorReference,
    EXPECTED_CLASSIFICATION_CATEGORY_COUNT,
)
from app.domain.product_profile import (
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
    build_product_profile_es_document_id,
)
from app.domain.vector_index import (
    CategoryVectorDocument,
    ProductProfileVectorDocument,
    ProductVectorDocument,
    VectorWriteResult,
)
from app.shared.constants import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_ELASTICSEARCH_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_ELASTICSEARCH_MAX_RETRIES,
    DEFAULT_ELASTICSEARCH_READ_TIMEOUT_SECONDS,
    DEFAULT_ELASTICSEARCH_RETRY_BACKOFF_SECONDS,
)
from app.shared.exceptions import (
    VectorIndexContractError,
    VectorIndexResponseError,
    VectorIndexUnavailableError,
)


DEFAULT_VECTOR_INDEX_PREFIX = "bid-agent"
VECTOR_INDEX_SCHEMA_VERSION = 1
CATEGORY_VECTOR_INDEX_NAME = (
    f"{DEFAULT_VECTOR_INDEX_PREFIX}-category-vectors-v{VECTOR_INDEX_SCHEMA_VERSION}"
)
PRODUCT_VECTOR_INDEX_NAME = (
    f"{DEFAULT_VECTOR_INDEX_PREFIX}-product-vectors-v{VECTOR_INDEX_SCHEMA_VERSION}"
)
PRODUCT_PROFILE_VECTOR_INDEX_NAME = (
    f"{DEFAULT_VECTOR_INDEX_PREFIX}-product-profile-vectors-v{VECTOR_INDEX_SCHEMA_VERSION}"
)
CATEGORY_VECTOR_READ_ALIAS = f"{DEFAULT_VECTOR_INDEX_PREFIX}-category-vectors-read"
CATEGORY_VECTOR_WRITE_ALIAS = f"{DEFAULT_VECTOR_INDEX_PREFIX}-category-vectors-write"
PRODUCT_VECTOR_READ_ALIAS = f"{DEFAULT_VECTOR_INDEX_PREFIX}-product-vectors-read"
PRODUCT_VECTOR_WRITE_ALIAS = f"{DEFAULT_VECTOR_INDEX_PREFIX}-product-vectors-write"
PRODUCT_PROFILE_VECTOR_READ_ALIAS = (
    f"{DEFAULT_VECTOR_INDEX_PREFIX}-product-profile-vectors-read"
)
PRODUCT_PROFILE_VECTOR_WRITE_ALIAS = (
    f"{DEFAULT_VECTOR_INDEX_PREFIX}-product-profile-vectors-write"
)
LEXICAL_INDEX_ANALYZER = "ik_max_word"
LEXICAL_SEARCH_ANALYZER = "ik_smart"
VECTOR_INDEX_TYPE = "int8_hnsw"
VECTOR_SIMILARITY = "cosine"
KNN_CANDIDATE_MULTIPLIER = 10
EXTERNAL_VERSION_TYPE = "external_gte"
BULK_CONTENT_TYPE = "application/x-ndjson"
RETRY_BACKOFF_EXPONENTIAL_BASE = 2
RETRYABLE_ES_STATUS_CODES = frozenset(
    {
        HTTPStatus.REQUEST_TIMEOUT,
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)


def _text_mapping(*, keyword_subfield: bool = False) -> dict[str, object]:
    mapping: dict[str, object] = {
        "type": "text",
        "analyzer": LEXICAL_INDEX_ANALYZER,
        "search_analyzer": LEXICAL_SEARCH_ANALYZER,
    }
    if keyword_subfield:
        mapping["fields"] = {"raw": {"type": "keyword", "ignore_above": 512}}
    return mapping


def _embedding_mapping() -> dict[str, object]:
    return {
        "type": "dense_vector",
        "dims": DEFAULT_EMBEDDING_DIMENSION,
        "index": True,
        "similarity": VECTOR_SIMILARITY,
        "index_options": {"type": VECTOR_INDEX_TYPE},
    }


def _require_finite_embedding(values: tuple[float, ...]) -> tuple[float, ...]:
    """拒绝空向量、布尔值和非有限数，避免向 ES 发送不可比较的 kNN 输入。"""
    if not values:
        raise ValueError("embedding must not be empty")
    normalized: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("embedding must contain only numeric values")
        normalized_value = float(value)
        if not math.isfinite(normalized_value):
            raise ValueError("embedding must contain only finite values")
        normalized.append(normalized_value)
    return tuple(normalized)


def _contains_contract(actual: object, expected: object) -> bool:
    """允许 ES 补充默认映射参数，但要求应用声明的每个契约值完全一致。"""
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            return False
        return all(
            key in actual and _contains_contract(actual[key], expected_value)
            for key, expected_value in expected.items()
        )
    return actual == expected


CATEGORY_INDEX_BODY: dict[str, object] = {
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "document_id": {"type": "keyword"},
            "category_id": {"type": "keyword"},
            "parent_id": {"type": "keyword"},
            "category_level": {"type": "short"},
            "category_status": {"type": "keyword"},
            "category_name": _text_mapping(keyword_subfield=True),
            "keywords": _text_mapping(keyword_subfield=True),
            "search_boost_terms": _text_mapping(keyword_subfield=True),
            "vector_type": {"type": "keyword"},
            "source_text": _text_mapping(),
            "source_hash": {"type": "keyword"},
            "model_name": {"type": "keyword"},
            "dimension": {"type": "short"},
            "generation": {"type": "long"},
            "embedding": _embedding_mapping(),
            "is_active": {"type": "boolean"},
            "indexed_at": {"type": "date"},
        },
    },
    "aliases": {
        CATEGORY_VECTOR_READ_ALIAS: {},
        CATEGORY_VECTOR_WRITE_ALIAS: {"is_write_index": True},
    },
}


PRODUCT_INDEX_BODY: dict[str, object] = {
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "document_id": {"type": "keyword"},
            "product_id": {"type": "keyword"},
            "category_id": {"type": "keyword"},
            "source_document_id": {"type": "keyword"},
            "product_name": _text_mapping(keyword_subfield=True),
            "product_model": _text_mapping(keyword_subfield=True),
            "product_status": {"type": "keyword"},
            "sequence_no": {"type": "integer"},
            "semantic_text": _text_mapping(),
            "source_hash": {"type": "keyword"},
            "source_refs": {"type": "object", "enabled": False},
            "model_name": {"type": "keyword"},
            "dimension": {"type": "short"},
            "generation": {"type": "long"},
            "embedding": _embedding_mapping(),
            "indexed_at": {"type": "date"},
        },
    },
    "aliases": {
        PRODUCT_VECTOR_READ_ALIAS: {},
        PRODUCT_VECTOR_WRITE_ALIAS: {"is_write_index": True},
    },
}


PRODUCT_PROFILE_INDEX_BODY: dict[str, object] = {
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "document_id": {"type": "keyword"},
            "product_id": {"type": "keyword"},
            "category_id": {"type": "keyword"},
            "source_document_id": {"type": "keyword"},
            "product_name": _text_mapping(keyword_subfield=True),
            "product_model": _text_mapping(keyword_subfield=True),
            "product_status": {"type": "keyword"},
            "vector_type": {"type": "keyword"},
            "source_text": _text_mapping(),
            "source_hash": {"type": "keyword"},
            "has_content": {"type": "boolean"},
            "model_name": {"type": "keyword"},
            "dimension": {"type": "short"},
            "generation": {"type": "long"},
            "embedding": _embedding_mapping(),
            "is_active": {"type": "boolean"},
            "indexed_at": {"type": "date"},
        },
    },
    "aliases": {
        PRODUCT_PROFILE_VECTOR_READ_ALIAS: {},
        PRODUCT_PROFILE_VECTOR_WRITE_ALIAS: {"is_write_index": True},
    },
}


class ElasticsearchVectorIndex:
    """使用版本化索引和确定性外部版本写入全文及稠密向量文档。"""

    def __init__(
        self,
        *,
        base_url: str,
        client: httpx.AsyncClient | None = None,
        connect_timeout_seconds: float = DEFAULT_ELASTICSEARCH_CONNECT_TIMEOUT_SECONDS,
        read_timeout_seconds: float = DEFAULT_ELASTICSEARCH_READ_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_ELASTICSEARCH_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_ELASTICSEARCH_RETRY_BACKOFF_SECONDS,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if not base_url.strip():
            raise ValueError("Elasticsearch base URL must not be blank")
        if (
            connect_timeout_seconds <= 0
            or read_timeout_seconds <= 0
            or max_retries < 0
            or retry_backoff_seconds < 0
        ):
            raise ValueError("Elasticsearch retry configuration is invalid")
        self._base_url = base_url.rstrip("/")
        self._client = client
        self._timeout = httpx.Timeout(
            connect=connect_timeout_seconds,
            read=read_timeout_seconds,
            write=read_timeout_seconds,
            pool=connect_timeout_seconds,
        )
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._now = now or (lambda: datetime.now(UTC))

    async def ensure_indices(self) -> None:
        """只创建缺失索引；已有索引映射不兼容时拒绝静默修改。"""
        await self._ensure_index(CATEGORY_VECTOR_INDEX_NAME, CATEGORY_INDEX_BODY)
        await self._ensure_index(PRODUCT_VECTOR_INDEX_NAME, PRODUCT_INDEX_BODY)
        await self._ensure_index(
            PRODUCT_PROFILE_VECTOR_INDEX_NAME,
            PRODUCT_PROFILE_INDEX_BODY,
        )

    async def upsert_category_documents(
        self,
        documents: tuple[CategoryVectorDocument, ...],
    ) -> tuple[VectorWriteResult, ...]:
        return await self._bulk_models(CATEGORY_VECTOR_WRITE_ALIAS, documents)

    async def deactivate_category_documents(
        self,
        category: CategoryProfile,
    ) -> tuple[VectorWriteResult, ...]:
        """用高代次不可检索占位文档覆盖六类旧向量，防止延迟任务写活。"""
        indexed_at = self._format_datetime(self._now())
        actions: list[tuple[str, int, dict[str, object]]] = []
        for vector_type in CategoryVectorType:
            document_id = build_category_vector_es_document_id(category.id, vector_type)
            actions.append(
                (
                    document_id,
                    category.embedding_generation,
                    {
                        "document_id": document_id,
                        "category_id": str(category.id),
                        "parent_id": (
                            str(category.parent_id)
                            if category.parent_id is not None
                            else None
                        ),
                        "category_level": category.category_level,
                        "category_status": category.status.value,
                        "category_name": category.name,
                        "keywords": list(category.keywords),
                        "search_boost_terms": list(category.search_boost_terms),
                        "vector_type": vector_type.value,
                        "generation": category.embedding_generation,
                        "is_active": False,
                        "indexed_at": indexed_at,
                    },
                )
            )
        return await self._bulk_actions(CATEGORY_VECTOR_WRITE_ALIAS, tuple(actions))

    async def upsert_product_documents(
        self,
        documents: tuple[ProductVectorDocument, ...],
    ) -> tuple[VectorWriteResult, ...]:
        return await self._bulk_models(PRODUCT_VECTOR_WRITE_ALIAS, documents)

    async def upsert_product_profile_documents(
        self,
        documents: tuple[ProductProfileVectorDocument, ...],
    ) -> tuple[VectorWriteResult, ...]:
        return await self._bulk_models(
            PRODUCT_PROFILE_VECTOR_WRITE_ALIAS,
            documents,
        )

    async def load_product_profile_vectors(
        self,
        *,
        product_id: UUID,
        expected_embeddings: tuple[ProductProfileEmbeddingMetadata, ...],
    ) -> dict[ProductProfileAspect, tuple[float, ...]]:
        """读取五个当前 Product 画像向量，并逐字段核对 PostgreSQL 元数据。"""
        expected_by_id: dict[str, tuple[ProductProfileAspect, ProductProfileEmbeddingMetadata]] = {}
        for item in expected_embeddings:
            if item.vector_type.value not in {aspect.value for aspect in ProductProfileAspect}:
                raise ValueError("classification only accepts five product profile vectors")
            aspect = ProductProfileAspect(item.vector_type.value)
            document_id = build_product_profile_es_document_id(product_id, item.vector_type)
            if document_id in expected_by_id:
                raise ValueError("product profile vector metadata contains duplicates")
            expected_by_id[document_id] = (aspect, item)
        if len(expected_by_id) != len(ProductProfileAspect):
            raise ValueError("classification requires complete five product profile vectors")
        response = await self._request(
            "POST",
            f"/{PRODUCT_PROFILE_VECTOR_READ_ALIAS}/_mget",
            json_body={"ids": list(expected_by_id)},
        )
        if not response.is_success:
            raise VectorIndexResponseError(
                f"Elasticsearch product profile vector lookup failed with status {response.status_code}"
            )
        try:
            docs = response.json()["docs"]
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexResponseError(
                "Elasticsearch product profile mget response is invalid"
            ) from error
        if not isinstance(docs, list) or len(docs) != len(expected_by_id):
            raise VectorIndexResponseError(
                "Elasticsearch product profile vector set is incomplete"
            )
        parsed: dict[ProductProfileAspect, tuple[float, ...]] = {}
        for doc in docs:
            try:
                document_id = doc["_id"]
                found = doc["found"] is True
                source = doc["_source"]
                expected = expected_by_id.get(document_id)
                if expected is None:
                    raise ValueError("unexpected product profile document")
                aspect, metadata = expected
                valid = (
                    found
                    and source["document_id"] == document_id
                    and source["product_id"] == str(product_id)
                    and source["vector_type"] == aspect.value
                    and source["source_hash"] == metadata.source_hash
                    and source["model_name"] == metadata.model_name
                    and source["dimension"] == metadata.dimension
                    and source["generation"] == metadata.generation
                    and source["has_content"] is True
                )
                embedding = _require_finite_embedding(tuple(source["embedding"]))
            except (KeyError, TypeError, ValueError) as error:
                raise VectorIndexResponseError(
                    "Elasticsearch product profile vector snapshot is invalid"
                ) from error
            if not valid or aspect in parsed:
                raise VectorIndexResponseError(
                    "Elasticsearch product profile vector snapshot is stale or duplicate"
                )
            parsed[aspect] = embedding
        if set(parsed) != set(ProductProfileAspect):
            raise VectorIndexResponseError(
                "Elasticsearch product profile vector set is incomplete"
            )
        return parsed

    async def retrieve_category_similarities(
        self,
        *,
        query_vectors: Mapping[ProductProfileAspect, tuple[float, ...]],
        expected_vectors: tuple[ClassificationCategoryVectorReference, ...],
    ) -> tuple[CategoryAspectSimilarity, ...]:
        """一次 msearch 执行五个同类型 kNN，并返回原始 cosine 五乘七矩阵。"""
        if set(query_vectors) != set(ProductProfileAspect):
            raise ValueError("classification query vectors must contain five aspects")
        normalized_queries = {
            aspect: _require_finite_embedding(tuple(query_vectors[aspect]))
            for aspect in ProductProfileAspect
        }
        expected_by_aspect: dict[
            ProductProfileAspect, dict[str, ClassificationCategoryVectorReference]
        ] = {aspect: {} for aspect in ProductProfileAspect}
        category_ids: set[UUID] = set()
        for item in expected_vectors:
            by_id = expected_by_aspect[item.aspect]
            if item.document_id in by_id:
                raise ValueError("category vector metadata contains duplicates")
            by_id[item.document_id] = item
            category_ids.add(item.category_id)
        if len(category_ids) != EXPECTED_CLASSIFICATION_CATEGORY_COUNT or any(
            len(items) != EXPECTED_CLASSIFICATION_CATEGORY_COUNT
            for items in expected_by_aspect.values()
        ):
            raise ValueError("classification requires a complete five by seven category matrix")
        lines: list[str] = []
        for aspect in ProductProfileAspect:
            expected = expected_by_aspect[aspect]
            lines.append("{}")
            lines.append(
                json.dumps(
                    {
                        "size": EXPECTED_CLASSIFICATION_CATEGORY_COUNT,
                        "_source": [
                            "document_id",
                            "category_id",
                            "category_name",
                            "category_level",
                            "vector_type",
                            "source_hash",
                            "model_name",
                            "dimension",
                            "generation",
                            "is_active",
                        ],
                        "knn": {
                            "field": "embedding",
                            "query_vector": list(normalized_queries[aspect]),
                            "k": EXPECTED_CLASSIFICATION_CATEGORY_COUNT,
                            "num_candidates": 70,
                            "filter": {
                                "bool": {
                                    "filter": [
                                        {"terms": {"document_id": list(expected)}},
                                        {"term": {"vector_type": aspect.value}},
                                        {"term": {"is_active": True}},
                                    ]
                                }
                            },
                        },
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        response = await self._request(
            "POST",
            f"/{CATEGORY_VECTOR_READ_ALIAS}/_msearch",
            content=("\n".join(lines) + "\n").encode("utf-8"),
            headers={"Content-Type": BULK_CONTENT_TYPE},
        )
        if not response.is_success:
            raise VectorIndexResponseError(
                f"Elasticsearch category msearch failed with status {response.status_code}"
            )
        try:
            responses = response.json()["responses"]
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexResponseError(
                "Elasticsearch category msearch response is invalid"
            ) from error
        if not isinstance(responses, list) or len(responses) != len(ProductProfileAspect):
            raise VectorIndexResponseError(
                "Elasticsearch category msearch response count is invalid"
            )
        parsed: list[CategoryAspectSimilarity] = []
        for aspect, item_response in zip(ProductProfileAspect, responses, strict=True):
            try:
                hits = item_response["hits"]["hits"]
            except (KeyError, TypeError) as error:
                raise VectorIndexResponseError(
                    "Elasticsearch category kNN hits are invalid"
                ) from error
            expected = expected_by_aspect[aspect]
            if not isinstance(hits, list) or len(hits) != len(expected):
                raise VectorIndexResponseError(
                    "Elasticsearch category kNN result is not a complete seven-category set"
                )
            seen: set[str] = set()
            for hit in hits:
                try:
                    document_id = hit["_id"]
                    score = float(hit["_score"])
                    source = hit["_source"]
                    reference = expected.get(document_id)
                    valid = (
                        reference is not None
                        and document_id not in seen
                        and source["document_id"] == document_id
                        and source["category_id"] == str(reference.category_id)
                        and source["category_name"] == reference.category_name
                        and source["category_level"] == reference.category_level
                        and source["vector_type"] == aspect.value
                        and source["source_hash"] == reference.source_hash
                        and source["model_name"] == reference.model_name
                        and source["dimension"] == reference.dimension
                        and source["generation"] == reference.generation
                        and source["is_active"] is True
                    )
                except (KeyError, TypeError, ValueError):
                    valid = False
                    reference = None
                if not valid or reference is None:
                    raise VectorIndexResponseError(
                        "Elasticsearch category kNN hit is stale or invalid"
                    )
                seen.add(document_id)
                raw_cosine = max(-1.0, min(1.0, (2.0 * score) - 1.0))
                parsed.append(
                    CategoryAspectSimilarity(
                        category_id=reference.category_id,
                        category_name=reference.category_name,
                        aspect=aspect,
                        cosine_similarity=raw_cosine,
                    )
                )
        return tuple(parsed)

    async def retrieve_bid_device_category_similarities(
        self,
        *,
        query_vectors: Mapping[CategorySemanticAspect, tuple[float, ...]],
        expected_vectors: tuple[BidDeviceCategoryVectorReference, ...],
    ) -> tuple[BidDeviceCategoryAspectSimilarity, ...]:
        """仅对设备实际存在的方面执行同类型 kNN，并校验七类当前快照。"""
        aspects = tuple(query_vectors)
        if not aspects or any(aspect not in CategorySemanticAspect for aspect in aspects):
            raise ValueError("device category query requires known semantic aspects")
        normalized_queries: dict[CategorySemanticAspect, tuple[float, ...]] = {}
        for aspect in aspects:
            values = _require_finite_embedding(tuple(query_vectors[aspect]))
            if len(values) != DEFAULT_EMBEDDING_DIMENSION:
                raise ValueError("device category query vector dimension is invalid")
            normalized_queries[aspect] = values

        expected_by_aspect: dict[
            CategorySemanticAspect, dict[str, BidDeviceCategoryVectorReference]
        ] = {aspect: {} for aspect in aspects}
        category_ids: set[UUID] = set()
        for item in expected_vectors:
            if item.aspect not in expected_by_aspect:
                raise ValueError("category vector contains an absent device aspect")
            document_id = build_category_vector_es_document_id(
                item.category_id,
                CategoryVectorType(item.aspect.value),
            )
            by_id = expected_by_aspect[item.aspect]
            if document_id in by_id:
                raise ValueError("category vector metadata contains duplicates")
            by_id[document_id] = item
            category_ids.add(item.category_id)
        category_count = len(category_ids)
        if category_count != EXPECTED_CLASSIFICATION_CATEGORY_COUNT or any(
            len(items) != category_count for items in expected_by_aspect.values()
        ):
            raise ValueError(
                "device classification requires a complete sparse-by-seven category matrix"
            )

        lines: list[str] = []
        for aspect in aspects:
            expected = expected_by_aspect[aspect]
            lines.append("{}")
            lines.append(
                json.dumps(
                    {
                        "size": category_count,
                        "_source": [
                            "document_id",
                            "category_id",
                            "category_name",
                            "vector_type",
                            "source_hash",
                            "model_name",
                            "dimension",
                            "generation",
                            "is_active",
                        ],
                        "knn": {
                            "field": "embedding",
                            "query_vector": list(normalized_queries[aspect]),
                            "k": category_count,
                            "num_candidates": category_count
                            * KNN_CANDIDATE_MULTIPLIER,
                            "filter": {
                                "bool": {
                                    "filter": [
                                        {"terms": {"document_id": list(expected)}},
                                        {"term": {"vector_type": aspect.value}},
                                        {"term": {"is_active": True}},
                                    ]
                                }
                            },
                        },
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
        response = await self._request(
            "POST",
            f"/{CATEGORY_VECTOR_READ_ALIAS}/_msearch",
            content=("\n".join(lines) + "\n").encode("utf-8"),
            headers={"Content-Type": BULK_CONTENT_TYPE},
        )
        if not response.is_success:
            raise VectorIndexResponseError(
                "Elasticsearch device category msearch failed with status "
                f"{response.status_code}"
            )
        try:
            responses = response.json()["responses"]
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexResponseError(
                "Elasticsearch device category msearch response is invalid"
            ) from error
        if not isinstance(responses, list) or len(responses) != len(aspects):
            raise VectorIndexResponseError(
                "Elasticsearch device category msearch response count is invalid"
            )

        parsed: list[BidDeviceCategoryAspectSimilarity] = []
        for aspect, item_response in zip(aspects, responses, strict=True):
            try:
                hits = item_response["hits"]["hits"]
            except (KeyError, TypeError) as error:
                raise VectorIndexResponseError(
                    "Elasticsearch device category kNN hits are invalid"
                ) from error
            expected = expected_by_aspect[aspect]
            if not isinstance(hits, list) or len(hits) != category_count:
                raise VectorIndexResponseError(
                    "Elasticsearch device category kNN result is not a complete seven-category set"
                )
            seen: set[str] = set()
            for hit in hits:
                try:
                    document_id = hit["_id"]
                    score = float(hit["_score"])
                    source = hit["_source"]
                    reference = expected.get(document_id)
                    valid = (
                        reference is not None
                        and document_id not in seen
                        and source["document_id"] == document_id
                        and source["category_id"] == str(reference.category_id)
                        and source["category_name"] == reference.category_name
                        and source["vector_type"] == aspect.value
                        and source["source_hash"] == reference.source_hash
                        and source["model_name"] == reference.model_name
                        and source["dimension"] == reference.dimension
                        and source["generation"] == reference.generation
                        and source["is_active"] is True
                    )
                except (KeyError, TypeError, ValueError):
                    valid = False
                    reference = None
                if not valid or reference is None:
                    raise VectorIndexResponseError(
                        "Elasticsearch device category kNN hit is stale or invalid"
                    )
                seen.add(document_id)
                parsed.append(
                    BidDeviceCategoryAspectSimilarity(
                        category_id=reference.category_id,
                        category_name=reference.category_name,
                        aspect=aspect,
                        cosine_similarity=max(
                            -1.0,
                            min(1.0, (2.0 * score) - 1.0),
                        ),
                    )
                )
        return tuple(parsed)

    async def sync_product_category_projection(
        self,
        *,
        product_id: UUID,
        category_id: UUID | None,
        semantic_texts: tuple[ProductSemanticText, ...],
        profile_embeddings: tuple[ProductProfileEmbeddingMetadata, ...],
    ) -> None:
        """仅在文档 hash 与 generation 仍匹配 PG 快照时更新冗余 category_id。"""
        semantic_snapshots = {
            item.es_document_id: {
                "source_hash": item.source_hash,
                "generation": item.embedding_generation,
            }
            for item in semantic_texts
        }
        profile_snapshots = {
            build_product_profile_es_document_id(product_id, item.vector_type): {
                "source_hash": item.source_hash,
                "generation": item.generation,
            }
            for item in profile_embeddings
        }
        await self._conditional_category_update(
            PRODUCT_VECTOR_WRITE_ALIAS,
            product_id=product_id,
            category_id=category_id,
            snapshots=semantic_snapshots,
        )
        if profile_snapshots:
            await self._conditional_category_update(
                PRODUCT_PROFILE_VECTOR_WRITE_ALIAS,
                product_id=product_id,
                category_id=category_id,
                snapshots=profile_snapshots,
            )

    async def _conditional_category_update(
        self,
        write_alias: str,
        *,
        product_id: UUID,
        category_id: UUID | None,
        snapshots: Mapping[str, Mapping[str, object]],
    ) -> None:
        if not snapshots:
            raise ValueError("category projection snapshot must not be empty")
        script = (
            "def expected=params.snapshots[ctx._id]; "
            "if (expected == null || ctx._source.product_id != params.product_id || "
            "ctx._source.source_hash != expected.source_hash || "
            "ctx._source.generation != expected.generation) { ctx.op='noop'; } "
            "else { ctx._source.category_id=params.category_id; }"
        )
        response = await self._request(
            "POST",
            f"/{write_alias}/_update_by_query",
            params={"conflicts": "abort", "refresh": "true"},
            json_body={
                "query": {"ids": {"values": list(snapshots)}},
                "script": {
                    "lang": "painless",
                    "source": script,
                    "params": {
                        "snapshots": snapshots,
                        "product_id": str(product_id),
                        "category_id": str(category_id) if category_id is not None else None,
                    },
                },
            },
        )
        if not response.is_success:
            raise VectorIndexResponseError(
                f"Elasticsearch category projection failed with status {response.status_code}"
            )
        try:
            body = response.json()
            valid = (
                body["total"] == len(snapshots)
                and body["updated"] == len(snapshots)
                and body.get("version_conflicts", 0) == 0
                and not body.get("failures", [])
            )
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexResponseError(
                "Elasticsearch category projection response is invalid"
            ) from error
        if not valid:
            raise VectorIndexResponseError(
                "Elasticsearch category projection snapshot is stale or incomplete"
            )

    async def hybrid_retrieve(
        self,
        *,
        product_id: UUID,
        expected_documents: tuple[ProductSemanticText, ...],
        bm25_query: str,
        vector_query: str,
        query_vector: tuple[float, ...],
        top_k: int,
        vector_min_similarity: float,
    ) -> tuple[ProductSemanticCandidate, ...]:
        """在原全文索引执行两路召回，并按 PG 当前 hash/generation 严格过滤。"""
        normalized_bm25 = bm25_query.strip()
        normalized_vector_query = vector_query.strip()
        if not normalized_bm25 or not normalized_vector_query:
            raise ValueError("product profile retrieval query must not be blank")
        if not expected_documents or top_k <= 0:
            raise ValueError("product profile retrieval snapshot and top_k are required")
        if not -1 <= vector_min_similarity <= 1:
            raise ValueError("product profile vector similarity threshold is invalid")
        query_vector_values = tuple(float(value) for value in query_vector)
        if len(query_vector_values) != DEFAULT_EMBEDDING_DIMENSION:
            raise ValueError("product profile query vector dimension is invalid")
        expected_by_id = {item.es_document_id: item for item in expected_documents}
        if (
            len(expected_by_id) != len(expected_documents)
            or any(item.product_id != product_id for item in expected_documents)
        ):
            raise ValueError("product profile retrieval snapshot is inconsistent")
        document_ids = list(expected_by_id)
        filters: list[dict[str, object]] = [
            {"term": {"product_id": str(product_id)}},
            {"terms": {"document_id": document_ids}},
        ]
        bm25_body: dict[str, object] = {
            "size": top_k,
            "_source": [
                "document_id",
                "product_id",
                "sequence_no",
                "semantic_text",
                "source_hash",
                "generation",
            ],
            "query": {
                "bool": {
                    "filter": filters,
                    "must": {"match": {"semantic_text": normalized_bm25}},
                }
            },
        }
        vector_body: dict[str, object] = {
            "size": top_k,
            "_source": bm25_body["_source"],
            "knn": {
                "field": "embedding",
                "query_vector": list(query_vector_values),
                "k": top_k,
                "num_candidates": max(top_k, top_k * KNN_CANDIDATE_MULTIPLIER),
                "similarity": vector_min_similarity,
                "filter": {"bool": {"filter": filters}},
            },
        }
        bm25_response = await self._request(
            "POST",
            f"/{PRODUCT_VECTOR_READ_ALIAS}/_search",
            json_body=bm25_body,
        )
        vector_response = await self._request(
            "POST",
            f"/{PRODUCT_VECTOR_READ_ALIAS}/_search",
            json_body=vector_body,
        )
        bm25_hits = self._parse_semantic_hits(
            bm25_response,
            expected_by_id,
            product_id,
            vector_channel=False,
        )
        vector_hits = self._parse_semantic_hits(
            vector_response,
            expected_by_id,
            product_id,
            vector_channel=True,
        )
        merged: dict[str, ProductSemanticCandidate] = {
            item.document_id: item for item in bm25_hits
        }
        for item in vector_hits:
            existing = merged.get(item.document_id)
            if existing is None:
                merged[item.document_id] = item
            else:
                merged[item.document_id] = existing.model_copy(
                    update={"vector_similarity": item.vector_similarity}
                )
        return tuple(merged.values())

    @staticmethod
    def _parse_semantic_hits(
        response: httpx.Response,
        expected_by_id: Mapping[str, ProductSemanticText],
        product_id: UUID,
        *,
        vector_channel: bool,
    ) -> tuple[ProductSemanticCandidate, ...]:
        if not response.is_success:
            raise VectorIndexResponseError(
                f"Elasticsearch product retrieval failed with status {response.status_code}"
            )
        try:
            hits = response.json()["hits"]["hits"]
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexResponseError(
                "Elasticsearch product retrieval response is invalid"
            ) from error
        if not isinstance(hits, list):
            raise VectorIndexResponseError(
                "Elasticsearch product retrieval hits are invalid"
            )
        parsed: list[ProductSemanticCandidate] = []
        seen: set[str] = set()
        for hit in hits:
            try:
                document_id = hit["_id"]
                score = float(hit["_score"])
                source = hit["_source"]
                expected = expected_by_id.get(document_id)
                valid = (
                    expected is not None
                    and document_id not in seen
                    and source["document_id"] == document_id
                    and source["product_id"] == str(product_id)
                    and source["sequence_no"] == expected.sequence_no
                    and source["source_hash"] == expected.source_hash
                    and source["generation"] == expected.embedding_generation
                )
            except (KeyError, TypeError, ValueError):
                valid = False
                expected = None
            if not valid or expected is None:
                continue
            seen.add(document_id)
            if vector_channel:
                similarity = max(-1.0, min(1.0, (2.0 * score) - 1.0))
                parsed.append(
                    ProductSemanticCandidate(
                        document_id=document_id,
                        sequence_no=expected.sequence_no,
                        semantic_text=expected.semantic_text,
                        source_hash=expected.source_hash,
                        generation=expected.embedding_generation,
                        vector_similarity=similarity,
                    )
                )
            elif score > 0:
                parsed.append(
                    ProductSemanticCandidate(
                        document_id=document_id,
                        sequence_no=expected.sequence_no,
                        semantic_text=expected.semantic_text,
                        source_hash=expected.source_hash,
                        generation=expected.embedding_generation,
                        bm25_score=score,
                    )
                )
        return tuple(parsed)

    async def _ensure_index(
        self,
        index_name: str,
        body: Mapping[str, object],
    ) -> None:
        response = await self._request("GET", f"/{index_name}")
        if response.status_code == HTTPStatus.NOT_FOUND:
            created = await self._request("PUT", f"/{index_name}", json_body=body)
            if not created.is_success:
                raise VectorIndexContractError(
                    f"Elasticsearch index creation failed with status {created.status_code}"
                )
            return
        if not response.is_success:
            raise VectorIndexUnavailableError(
                f"Elasticsearch index lookup failed with status {response.status_code}"
            )
        self._validate_existing_mapping(index_name, response, body)

    @staticmethod
    def _validate_existing_mapping(
        index_name: str,
        response: httpx.Response,
        expected_body: Mapping[str, object],
    ) -> None:
        try:
            actual_index = response.json()[index_name]
            actual_mapping = actual_index["mappings"]
            actual_aliases = actual_index["aliases"]
            expected_mapping = expected_body["mappings"]
            expected_aliases = expected_body["aliases"]
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexContractError(
                "Existing Elasticsearch index mapping response is invalid"
            ) from error
        if not _contains_contract(
            actual_mapping,
            expected_mapping,
        ) or not _contains_contract(actual_aliases, expected_aliases):
            raise VectorIndexContractError(
                "Existing Elasticsearch index mapping is incompatible"
            )

    async def _bulk_models(
        self,
        write_alias: str,
        documents: tuple[
            CategoryVectorDocument | ProductVectorDocument | ProductProfileVectorDocument,
            ...,
        ],
    ) -> tuple[VectorWriteResult, ...]:
        indexed_at = self._format_datetime(self._now())
        actions = tuple(
            (
                document.document_id,
                document.generation,
                {
                    **document.model_dump(mode="json"),
                    "indexed_at": indexed_at,
                },
            )
            for document in documents
        )
        return await self._bulk_actions(write_alias, actions)

    async def _bulk_actions(
        self,
        write_alias: str,
        actions: tuple[tuple[str, int, dict[str, object]], ...],
    ) -> tuple[VectorWriteResult, ...]:
        if not actions:
            raise ValueError("Elasticsearch bulk actions must not be empty")
        pending = list(range(len(actions)))
        results: dict[int, VectorWriteResult] = {}
        for attempt in range(self._max_retries + 1):
            subset = tuple(actions[index] for index in pending)
            response = await self._post_bulk(write_alias, subset)
            parsed = self._parse_bulk(response, subset)
            next_pending: list[int] = []
            for original_index, result in zip(pending, parsed, strict=True):
                if result.retryable and attempt < self._max_retries:
                    next_pending.append(original_index)
                else:
                    results[original_index] = result
            if not next_pending:
                break
            pending = next_pending
            await asyncio.sleep(
                self._retry_backoff_seconds
                * (RETRY_BACKOFF_EXPONENTIAL_BASE**attempt)
            )
        return tuple(results[index] for index in range(len(actions)))

    async def _post_bulk(
        self,
        write_alias: str,
        actions: tuple[tuple[str, int, dict[str, object]], ...],
    ) -> httpx.Response:
        lines: list[str] = []
        for document_id, generation, source in actions:
            lines.append(
                json.dumps(
                    {
                        "index": {
                            "_id": document_id,
                            "version": generation,
                            "version_type": EXTERNAL_VERSION_TYPE,
                        }
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            lines.append(
                json.dumps(source, ensure_ascii=False, separators=(",", ":"))
            )
        payload = ("\n".join(lines) + "\n").encode("utf-8")
        return await self._request(
            "POST",
            f"/{write_alias}/_bulk",
            content=payload,
            params={"refresh": "wait_for"},
            headers={"Content-Type": BULK_CONTENT_TYPE},
        )

    @staticmethod
    def _parse_bulk(
        response: httpx.Response,
        actions: tuple[tuple[str, int, dict[str, object]], ...],
    ) -> tuple[VectorWriteResult, ...]:
        if not response.is_success:
            retryable = response.status_code in RETRYABLE_ES_STATUS_CODES
            return tuple(
                VectorWriteResult(
                    document_id=document_id,
                    succeeded=False,
                    retryable=retryable,
                    error_code=f"ELASTICSEARCH_{response.status_code}",
                )
                for document_id, _, _ in actions
            )
        try:
            items = response.json()["items"]
        except (KeyError, TypeError, ValueError) as error:
            raise VectorIndexResponseError(
                "Elasticsearch bulk response does not contain items"
            ) from error
        if not isinstance(items, list) or len(items) != len(actions):
            raise VectorIndexResponseError(
                "Elasticsearch bulk result count does not match actions"
            )
        results: list[VectorWriteResult] = []
        for (document_id, _, _), item in zip(actions, items, strict=True):
            try:
                action_result = item["index"]
                status = action_result["status"]
            except (KeyError, TypeError) as error:
                raise VectorIndexResponseError(
                    "Elasticsearch bulk item is invalid"
                ) from error
            if not isinstance(status, int):
                raise VectorIndexResponseError(
                    "Elasticsearch bulk item status is invalid"
                )
            succeeded = HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES
            results.append(
                VectorWriteResult(
                    document_id=document_id,
                    succeeded=succeeded,
                    retryable=(not succeeded and status in RETRYABLE_ES_STATUS_CODES),
                    error_code=None if succeeded else f"ELASTICSEARCH_{status}",
                )
            )
        return tuple(results)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, object] | None = None,
        content: bytes | None = None,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._send(
                    method,
                    path,
                    json_body=json_body,
                    content=content,
                    params=params,
                    headers=headers,
                )
                if response.status_code not in RETRYABLE_ES_STATUS_CODES:
                    return response
                last_error = httpx.HTTPStatusError(
                    "retryable Elasticsearch response",
                    request=response.request,
                    response=response,
                )
            except httpx.TransportError as error:
                last_error = error
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds
                    * (RETRY_BACKOFF_EXPONENTIAL_BASE**attempt)
                )
        raise VectorIndexUnavailableError(
            "Elasticsearch request exhausted bounded retries"
        ) from last_error

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json_body: Mapping[str, object] | None,
        content: bytes | None,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str] | None,
    ) -> httpx.Response:
        kwargs: dict[str, Any] = {
            "params": params,
            "headers": headers,
            "timeout": self._timeout,
        }
        if json_body is not None:
            kwargs["json"] = json_body
        if content is not None:
            kwargs["content"] = content
        endpoint = f"{self._base_url}{path}"
        if self._client is not None:
            return await self._client.request(method, endpoint, **kwargs)
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.request(method, endpoint, **kwargs)

    @staticmethod
    def _format_datetime(value: datetime) -> str:
        if value.tzinfo is None:
            raise ValueError("Elasticsearch indexed_at must be timezone aware")
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
