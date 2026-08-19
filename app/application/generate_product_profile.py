from __future__ import annotations

import httpx
from uuid import UUID

from app.agents.product_profile_prompts import (
    PRODUCT_PROFILE_BM25_QUERIES,
    PRODUCT_PROFILE_VECTOR_QUERIES,
)
from app.application.ports.embedding_client import EmbeddingClient
from app.application.ports.product_profile_extractor import ProductProfileExtractor
from app.application.ports.product_profile_repository import ProductProfileRepository
from app.application.ports.product_semantic_retriever import ProductSemanticRetriever
from app.application.ports.reranker import Reranker
from app.application.ports.vector_index import VectorIndex
from app.application.sync_embeddings import EmbeddingSyncOutcome
from app.domain.product_profile import (
    PRODUCT_PROFILE_PROMPT_VERSION,
    PRODUCT_PROFILE_UNKNOWN_CONTENT,
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
    ProductProfileFailureStage,
    ProductProfileFeatureData,
    ProductProfileRetrievalEvidence,
    ProductProfileStatus,
    ProductProfileVectorType,
    ProductProfileWorkItem,
    build_product_profile_es_document_id,
    build_product_profile_sources,
)
from app.domain.vector_index import ProductProfileVectorDocument
from app.shared.exceptions import VectorIndexUnavailableError


PRODUCT_PROFILE_RETRIEVAL_TOP_K = 10
PRODUCT_PROFILE_RERANK_TOP_K = 5
PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY = 0.30
PRODUCT_PROFILE_RERANK_MIN_SCORE = 0.20


class GenerateProductProfileHandler:
    """从原全文向量混合召回证据，并生成五项当前 Product 画像。"""

    def __init__(
        self,
        *,
        repository: ProductProfileRepository,
        embedding_client: EmbeddingClient,
        retriever: ProductSemanticRetriever,
        reranker: Reranker,
        extractor: ProductProfileExtractor,
        retrieval_top_k: int = PRODUCT_PROFILE_RETRIEVAL_TOP_K,
        rerank_top_k: int = PRODUCT_PROFILE_RERANK_TOP_K,
        vector_min_similarity: float = PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY,
        rerank_min_score: float = PRODUCT_PROFILE_RERANK_MIN_SCORE,
    ) -> None:
        if retrieval_top_k <= 0 or rerank_top_k <= 0:
            raise ValueError("product profile retrieval limits must be positive")
        if not -1 <= vector_min_similarity <= 1:
            raise ValueError("product profile vector similarity threshold is invalid")
        if not 0 <= rerank_min_score <= 1:
            raise ValueError("product profile rerank threshold is invalid")
        self._repository = repository
        self._embedding_client = embedding_client
        self._retriever = retriever
        self._reranker = reranker
        self._extractor = extractor
        self._retrieval_top_k = retrieval_top_k
        self._rerank_top_k = rerank_top_k
        self._vector_min_similarity = vector_min_similarity
        self._rerank_min_score = rerank_min_score

    async def execute(
        self,
        work_item: ProductProfileWorkItem,
        worker_id: str,
    ) -> object:
        profile = work_item.profile
        if profile.status is not ProductProfileStatus.DIRTY:
            raise ValueError("profile extraction requires a DIRTY work item")
        ordered_aspects = tuple(ProductProfileAspect)
        vector_queries = tuple(
            PRODUCT_PROFILE_VECTOR_QUERIES[aspect] for aspect in ordered_aspects
        )
        try:
            query_vectors = await self._embedding_client.embed_texts(vector_queries)
        except Exception as error:
            return await self._handle_operation_failure(
                profile_id=profile.id,
                worker_id=worker_id,
                generation=profile.generation,
                stage=ProductProfileFailureStage.EMBEDDING,
                error=error,
            )
        if len(query_vectors) != len(ordered_aspects):
            await self._repository.mark_failed(
                profile.id,
                worker_id=worker_id,
                generation=profile.generation,
                stage=ProductProfileFailureStage.EMBEDDING,
                error_code="QUERY_EMBEDDING_COUNT_MISMATCH",
            )
            return EmbeddingSyncOutcome.PERMANENT_FAILURE

        features: list[ProductProfileFeatureData] = []
        for aspect, query_vector in zip(
            ordered_aspects,
            query_vectors,
            strict=True,
        ):
            vector_query = PRODUCT_PROFILE_VECTOR_QUERIES[aspect]
            try:
                candidates = await self._retriever.hybrid_retrieve(
                    product_id=profile.product.id,
                    expected_documents=work_item.semantic_texts,
                    bm25_query=PRODUCT_PROFILE_BM25_QUERIES[aspect],
                    vector_query=vector_query,
                    query_vector=query_vector,
                    top_k=self._retrieval_top_k,
                    vector_min_similarity=self._vector_min_similarity,
                )
            except Exception as error:
                return await self._handle_operation_failure(
                    profile_id=profile.id,
                    worker_id=worker_id,
                    generation=profile.generation,
                    stage=ProductProfileFailureStage.RETRIEVAL,
                    error=error,
                )
            if not candidates:
                features.append(self._unknown_feature(aspect))
                continue
            try:
                reranked = await self._reranker.rerank(
                    query=vector_query,
                    documents=tuple(item.semantic_text for item in candidates),
                    top_n=min(self._rerank_top_k, len(candidates)),
                )
            except Exception as error:
                return await self._handle_operation_failure(
                    profile_id=profile.id,
                    worker_id=worker_id,
                    generation=profile.generation,
                    stage=ProductProfileFailureStage.RERANK,
                    error=error,
                )
            accepted = tuple(
                item
                for item in reranked
                if item.score >= self._rerank_min_score
            )[: self._rerank_top_k]
            if not accepted:
                features.append(self._unknown_feature(aspect))
                continue
            selected = tuple(candidates[item.index] for item in accepted)
            try:
                extraction = await self._extractor.extract(
                    product_name=profile.product.name,
                    product_model=profile.product.model,
                    aspect=aspect,
                    query=vector_query,
                    candidates=selected,
                )
            except Exception as error:
                return await self._handle_operation_failure(
                    profile_id=profile.id,
                    worker_id=worker_id,
                    generation=profile.generation,
                    stage=ProductProfileFailureStage.EXTRACTION,
                    error=error,
                )
            retrieval_evidence = tuple(
                ProductProfileRetrievalEvidence(
                    document_id=candidate.document_id,
                    sequence_no=candidate.sequence_no,
                    source_hash=candidate.source_hash,
                    bm25_score=candidate.bm25_score,
                    vector_similarity=candidate.vector_similarity,
                    rerank_score=result.score,
                )
                for candidate, result in zip(selected, accepted, strict=True)
            )
            if extraction.content is None:
                features.append(
                    self._unknown_feature(
                        aspect,
                        retrieval_evidence=retrieval_evidence,
                    )
                )
            else:
                features.append(
                    ProductProfileFeatureData(
                        aspect=aspect,
                        content=extraction.content,
                        has_content=True,
                        evidence_document_ids=tuple(
                            extraction.evidence_document_ids
                        ),
                        retrieval_evidence=retrieval_evidence,
                    )
                )

        return await self._repository.save_extracted_profile(
            profile.id,
            worker_id=worker_id,
            generation=profile.generation,
            source_fingerprint=work_item.source_fingerprint,
            features=tuple(features),
            extractor_model=self._extractor.model_name,
            rerank_model=self._reranker.model_name,
            prompt_version=PRODUCT_PROFILE_PROMPT_VERSION,
        )

    @staticmethod
    def _unknown_feature(
        aspect: ProductProfileAspect,
        *,
        retrieval_evidence: tuple[ProductProfileRetrievalEvidence, ...] = (),
    ) -> ProductProfileFeatureData:
        return ProductProfileFeatureData(
            aspect=aspect,
            content=PRODUCT_PROFILE_UNKNOWN_CONTENT,
            has_content=False,
            evidence_document_ids=(),
            retrieval_evidence=retrieval_evidence,
        )

    async def _handle_operation_failure(
        self,
        *,
        profile_id: UUID,
        worker_id: str,
        generation: int,
        stage: ProductProfileFailureStage,
        error: Exception,
    ) -> EmbeddingSyncOutcome:
        """只持久化受限错误分类，禁止把远程响应正文或敏感请求写入数据库。"""
        if _is_retryable_profile_exception(error):
            await self._repository.release_lease(
                profile_id,
                worker_id,
                generation,
            )
            return EmbeddingSyncOutcome.RETRYABLE_FAILURE
        await self._repository.mark_failed(
            profile_id,
            worker_id=worker_id,
            generation=generation,
            stage=stage,
            error_code=type(error).__name__[:128],
        )
        return EmbeddingSyncOutcome.PERMANENT_FAILURE


class SyncProductProfileEmbeddingHandler:
    """把已生成的五项画像转换为六类独立 ES 向量投影。"""

    def __init__(
        self,
        *,
        repository: ProductProfileRepository,
        embedding_client: EmbeddingClient,
        vector_index: VectorIndex,
    ) -> None:
        self._repository = repository
        self._embedding_client = embedding_client
        self._vector_index = vector_index

    async def execute(
        self,
        work_item: ProductProfileWorkItem,
        worker_id: str,
    ) -> EmbeddingSyncOutcome:
        profile = work_item.profile
        if profile.status is not ProductProfileStatus.VECTOR_DIRTY:
            raise ValueError("profile vector sync requires a VECTOR_DIRTY work item")
        sources = build_product_profile_sources(profile.features)
        ordered_types = tuple(ProductProfileVectorType)
        source_texts = tuple(sources[item] for item in ordered_types)
        try:
            vectors = await self._embedding_client.embed_texts(source_texts)
        except Exception as error:
            if _is_retryable_profile_exception(error):
                await self._repository.release_lease(
                    profile.id,
                    worker_id,
                    profile.generation,
                )
                return EmbeddingSyncOutcome.RETRYABLE_FAILURE
            await self._repository.mark_failed(
                profile.id,
                worker_id=worker_id,
                generation=profile.generation,
                stage=ProductProfileFailureStage.EMBEDDING,
                error_code=type(error).__name__[:128],
            )
            return EmbeddingSyncOutcome.PERMANENT_FAILURE
        if len(vectors) != len(ordered_types):
            await self._repository.mark_failed(
                profile.id,
                worker_id=worker_id,
                generation=profile.generation,
                stage=ProductProfileFailureStage.EMBEDDING,
                error_code="EMBEDDING_COUNT_MISMATCH",
            )
            return EmbeddingSyncOutcome.PERMANENT_FAILURE

        content_by_type = {
            ProductProfileVectorType(feature.aspect.value): feature.has_content
            for feature in profile.features
        }
        content_by_type[ProductProfileVectorType.综合画像] = any(
            feature.has_content for feature in profile.features
        )
        product = profile.product
        metadata = tuple(
            ProductProfileEmbeddingMetadata(
                vector_type=vector_type,
                source_text=sources[vector_type],
                generation=profile.generation,
            )
            for vector_type in ordered_types
        )
        documents = tuple(
            ProductProfileVectorDocument(
                document_id=build_product_profile_es_document_id(
                    product.id,
                    vector_type,
                ),
                product_id=product.id,
                category_id=product.category_id,
                source_document_id=product.document_id,
                product_name=product.name,
                product_model=product.model,
                product_status=product.status,
                vector_type=vector_type,
                source_text=sources[vector_type],
                source_hash=item.source_hash,
                has_content=content_by_type[vector_type],
                generation=profile.generation,
                embedding=vector,
            )
            for vector_type, item, vector in zip(
                ordered_types,
                metadata,
                vectors,
                strict=True,
            )
        )
        try:
            results = await self._vector_index.upsert_product_profile_documents(
                documents
            )
        except VectorIndexUnavailableError:
            await self._repository.release_lease(
                profile.id,
                worker_id,
                profile.generation,
            )
            return EmbeddingSyncOutcome.RETRYABLE_FAILURE
        if len(results) != len(documents):
            await self._repository.mark_failed(
                profile.id,
                worker_id=worker_id,
                generation=profile.generation,
                stage=ProductProfileFailureStage.INDEX,
                error_code="VECTOR_RESULT_COUNT_MISMATCH",
            )
            return EmbeddingSyncOutcome.PERMANENT_FAILURE
        failures = tuple(item for item in results if not item.succeeded)
        if failures:
            if all(item.retryable for item in failures):
                await self._repository.release_lease(
                    profile.id,
                    worker_id,
                    profile.generation,
                )
                return EmbeddingSyncOutcome.RETRYABLE_FAILURE
            error_code = next(
                (item.error_code for item in failures if not item.retryable),
                "ELASTICSEARCH_PROFILE_WRITE_FAILED",
            )
            await self._repository.mark_failed(
                profile.id,
                worker_id=worker_id,
                generation=profile.generation,
                stage=ProductProfileFailureStage.INDEX,
                error_code=(error_code or "ELASTICSEARCH_PROFILE_WRITE_FAILED")[:128],
            )
            return EmbeddingSyncOutcome.PERMANENT_FAILURE
        await self._repository.save_embedding_metadata(
            profile.id,
            metadata,
            worker_id=worker_id,
            generation=profile.generation,
            source_fingerprint=work_item.source_fingerprint,
        )
        return EmbeddingSyncOutcome.COMPLETED


def _is_retryable_profile_exception(error: Exception) -> bool:
    if isinstance(error, VectorIndexUnavailableError):
        return True
    if isinstance(error, httpx.TransportError):
        return True
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {429, 500, 502, 503, 504}
    return False
