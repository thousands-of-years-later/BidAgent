from __future__ import annotations

from enum import StrEnum
from http import HTTPStatus

import httpx

from app.application.ports.category_profile_repository import CategoryProfileRepository
from app.application.ports.embedding_client import EmbeddingClient
from app.application.ports.product_repository import ProductRepository
from app.application.ports.vector_index import VectorIndex
from app.domain.category_profile import (
    CategoryEmbeddingMetadata,
    CategoryStatus,
    CategoryVectorType,
    build_category_vector_es_document_id,
)
from app.domain.vector_index import (
    CategoryEmbeddingWorkItem,
    CategoryVectorDocument,
    ProductEmbeddingWorkItem,
    ProductVectorDocument,
    VectorWriteResult,
)
from app.shared.exceptions import (
    EmbeddingResponseError,
    VectorIndexUnavailableError,
)


EMBEDDING_INVALID_RESPONSE_ERROR_CODE = "EMBEDDING_RESPONSE_INVALID"
EMBEDDING_SYNC_ERROR_CODE_MAX_LENGTH = 128
RETRYABLE_EXTERNAL_STATUS_CODES = frozenset(
    {
        HTTPStatus.REQUEST_TIMEOUT,
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)


class EmbeddingSyncOutcome(StrEnum):
    """单个数据库工作项完成一次外部同步后的确定性结果。"""

    COMPLETED = "COMPLETED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    PERMANENT_FAILURE = "PERMANENT_FAILURE"


class SyncCategoryEmbeddingHandler:
    """同步一个已领取类别的六条特征 content 及其向量投影。"""

    def __init__(
        self,
        repository: CategoryProfileRepository,
        embedding_client: EmbeddingClient,
        vector_index: VectorIndex,
    ) -> None:
        self._repository = repository
        self._embedding_client = embedding_client
        self._vector_index = vector_index

    async def execute(
        self,
        work_item: CategoryEmbeddingWorkItem,
        worker_id: str,
    ) -> EmbeddingSyncOutcome:
        category = work_item.category
        if category.status is not CategoryStatus.DONE:
            try:
                results = await self._vector_index.deactivate_category_documents(
                    category
                )
            except Exception as error:
                return await self._handle_category_exception(category, worker_id, error)
            failure = self._first_failure(results)
            if failure is not None:
                return await self._handle_category_write_failure(
                    category,
                    worker_id,
                    failure,
                )
            await self._repository.mark_embedding_not_applicable(
                category.id,
                worker_id=worker_id,
                generation=category.embedding_generation,
            )
            return EmbeddingSyncOutcome.NOT_APPLICABLE

        # 来源在领取租约的数据库事务中由特征表读取；handler 不再根据类别主体
        # 重新拼装文本，确保数据库、embedding 请求和 ES 原文使用同一份 content。
        sources = {
            item.vector_type: item.content for item in work_item.sources
        }
        ordered_types = tuple(CategoryVectorType)
        ordered_texts = tuple(sources[vector_type] for vector_type in ordered_types)
        try:
            vectors = await self._embedding_client.embed_texts(ordered_texts)
            if len(vectors) != len(ordered_types):
                raise EmbeddingResponseError(
                    "category embedding count does not match vector types"
                )
            documents = tuple(
                CategoryVectorDocument(
                    document_id=build_category_vector_es_document_id(
                        category.id,
                        vector_type,
                    ),
                    category_id=category.id,
                    parent_id=category.parent_id,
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
                    embedding=vector,
                )
                for vector_type, vector in zip(ordered_types, vectors, strict=True)
            )
            results = await self._vector_index.upsert_category_documents(documents)
        except Exception as error:
            return await self._handle_category_exception(category, worker_id, error)

        failure = self._first_failure(results)
        if failure is not None:
            return await self._handle_category_write_failure(
                category,
                worker_id,
                failure,
            )
        metadata = tuple(
            CategoryEmbeddingMetadata(
                vector_type=vector_type,
                source_text=sources[vector_type],
            )
            for vector_type in ordered_types
        )
        await self._repository.replace_embedding_metadata(
            category.id,
            metadata,
            worker_id=worker_id,
            generation=category.embedding_generation,
        )
        return EmbeddingSyncOutcome.COMPLETED

    async def _handle_category_exception(
        self,
        category,
        worker_id: str,
        error: Exception,
    ) -> EmbeddingSyncOutcome:
        if _is_retryable_exception(error):
            await self._repository.release_embedding_lease(
                category.id,
                worker_id,
                category.embedding_generation,
            )
            return EmbeddingSyncOutcome.RETRYABLE_FAILURE
        await self._repository.mark_embedding_failed(
            category.id,
            worker_id=worker_id,
            generation=category.embedding_generation,
        )
        return EmbeddingSyncOutcome.PERMANENT_FAILURE

    async def _handle_category_write_failure(
        self,
        category,
        worker_id: str,
        failure: VectorWriteResult,
    ) -> EmbeddingSyncOutcome:
        if failure.retryable:
            await self._repository.release_embedding_lease(
                category.id,
                worker_id,
                category.embedding_generation,
            )
            return EmbeddingSyncOutcome.RETRYABLE_FAILURE
        await self._repository.mark_embedding_failed(
            category.id,
            worker_id=worker_id,
            generation=category.embedding_generation,
        )
        return EmbeddingSyncOutcome.PERMANENT_FAILURE

    @staticmethod
    def _first_failure(
        results: tuple[VectorWriteResult, ...],
    ) -> VectorWriteResult | None:
        permanent = next(
            (item for item in results if not item.succeeded and not item.retryable),
            None,
        )
        if permanent is not None:
            return permanent
        return next((item for item in results if not item.succeeded), None)


class SyncProductEmbeddingBatchHandler:
    """按远程服务批量上限同步一批 Product 语义块。"""

    def __init__(
        self,
        repository: ProductRepository,
        embedding_client: EmbeddingClient,
        vector_index: VectorIndex,
    ) -> None:
        self._repository = repository
        self._embedding_client = embedding_client
        self._vector_index = vector_index

    async def execute(
        self,
        work_items: tuple[ProductEmbeddingWorkItem, ...],
        worker_id: str,
    ) -> tuple[EmbeddingSyncOutcome, ...]:
        if not work_items:
            raise ValueError("product embedding work batch must not be empty")
        texts = tuple(item.semantic_text.semantic_text for item in work_items)
        try:
            vectors = await self._embedding_client.embed_texts(texts)
            if len(vectors) != len(work_items):
                raise EmbeddingResponseError(
                    "product embedding count does not match work batch"
                )
            documents = tuple(
                self._build_product_document(item, vector)
                for item, vector in zip(work_items, vectors, strict=True)
            )
            write_results = await self._vector_index.upsert_product_documents(
                documents
            )
            if len(write_results) != len(work_items):
                raise EmbeddingResponseError(
                    "product vector write count does not match work batch"
                )
        except Exception as error:
            return await self._handle_batch_exception(work_items, worker_id, error)

        outcomes: list[EmbeddingSyncOutcome] = []
        retryable_ids = []
        for item, result in zip(work_items, write_results, strict=True):
            semantic = item.semantic_text
            if result.document_id != semantic.es_document_id:
                return await self._handle_batch_exception(
                    work_items,
                    worker_id,
                    EmbeddingResponseError(
                        "product vector result order does not match request"
                    ),
                )
            if result.succeeded:
                await self._repository.mark_embedding_ready(
                    item.product.id,
                    sequence_no=semantic.sequence_no,
                    source_hash=semantic.source_hash,
                    worker_id=worker_id,
                    generation=semantic.embedding_generation,
                )
                outcomes.append(EmbeddingSyncOutcome.COMPLETED)
            elif result.retryable:
                retryable_ids.append(semantic.id)
                outcomes.append(EmbeddingSyncOutcome.RETRYABLE_FAILURE)
            else:
                await self._repository.mark_embedding_failed(
                    item.product.id,
                    sequence_no=semantic.sequence_no,
                    error_code=_safe_error_code(result.error_code),
                    worker_id=worker_id,
                    generation=semantic.embedding_generation,
                )
                outcomes.append(EmbeddingSyncOutcome.PERMANENT_FAILURE)
        if retryable_ids:
            await self._repository.release_embedding_leases(
                tuple(retryable_ids),
                worker_id,
            )
        return tuple(outcomes)

    @staticmethod
    def _build_product_document(
        item: ProductEmbeddingWorkItem,
        vector: tuple[float, ...],
    ) -> ProductVectorDocument:
        product = item.product
        semantic = item.semantic_text
        return ProductVectorDocument(
            document_id=semantic.es_document_id,
            product_id=product.id,
            category_id=product.category_id,
            source_document_id=product.document_id,
            product_name=product.name,
            product_model=product.model,
            product_status=product.status,
            sequence_no=semantic.sequence_no,
            semantic_text=semantic.semantic_text,
            source_hash=semantic.source_hash,
            source_refs=semantic.source_refs,
            model_name=semantic.embedding_model,
            dimension=semantic.embedding_dimension,
            generation=semantic.embedding_generation,
            embedding=vector,
        )

    async def _handle_batch_exception(
        self,
        work_items: tuple[ProductEmbeddingWorkItem, ...],
        worker_id: str,
        error: Exception,
    ) -> tuple[EmbeddingSyncOutcome, ...]:
        if _is_retryable_exception(error):
            await self._repository.release_embedding_leases(
                tuple(item.semantic_text.id for item in work_items),
                worker_id,
            )
            return tuple(
                EmbeddingSyncOutcome.RETRYABLE_FAILURE for _ in work_items
            )
        error_code = _safe_error_code(
            EMBEDDING_INVALID_RESPONSE_ERROR_CODE
            if isinstance(error, EmbeddingResponseError)
            else type(error).__name__.upper()
        )
        for item in work_items:
            await self._repository.mark_embedding_failed(
                item.product.id,
                sequence_no=item.semantic_text.sequence_no,
                error_code=error_code,
                worker_id=worker_id,
                generation=item.semantic_text.embedding_generation,
            )
        return tuple(EmbeddingSyncOutcome.PERMANENT_FAILURE for _ in work_items)


def _is_retryable_exception(error: Exception) -> bool:
    if isinstance(error, VectorIndexUnavailableError | httpx.TransportError):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in RETRYABLE_EXTERNAL_STATUS_CODES
    return False


def _safe_error_code(value: str | None) -> str:
    normalized = (value or "VECTOR_INDEX_FAILURE").strip().upper()
    return normalized[:EMBEDDING_SYNC_ERROR_CODE_MAX_LENGTH]
