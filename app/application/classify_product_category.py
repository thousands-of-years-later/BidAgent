from __future__ import annotations

from decimal import Decimal
from typing import Awaitable, Never, TypeVar
from uuid import UUID

from app.agents.product_category_classification_output_schemas import (
    PRODUCT_CATEGORY_UNKNOWN_OUTPUT,
)
from app.agents.product_category_classification_prompts import (
    PRODUCT_CATEGORY_DISAMBIGUATION_PROMPT_VERSION,
)
from app.application.ports.embedding_client import EmbeddingClient
from app.application.ports.product_category_classification_repository import (
    ProductCategoryClassificationRepository,
)
from app.application.ports.product_category_disambiguator import (
    ProductCategoryDisambiguator,
)
from app.application.ports.product_category_retriever import ProductCategoryRetriever
from app.application.ports.product_semantic_retriever import ProductSemanticRetriever
from app.application.ports.reranker import Reranker
from app.domain.category_profile import BoundaryStatus, CategoryBoundary
from app.domain.product_category_classification import (
    DEFAULT_CATEGORY_SCORE_WEIGHTS,
    CategoryScore,
    CategoryScoringDecision,
    CategoryScoringRoute,
    ProductCategoryClassificationAnalysis,
    ProductCategoryClassificationRun,
    ProductCategoryClassificationWorkItem,
    ProductCategoryDecision,
    ProductCategoryDecisionSource,
    ProductCategoryFailureStage,
    ProductCategoryHumanReview,
    ProductCategoryHumanReviewReason,
    ProductCategoryMachineRunData,
    ProductCategoryRagEvidence,
    calculate_category_scores,
    decide_scoring_route,
)
from app.domain.product_profile import ProductProfileAspect, ProductSemanticCandidate


T = TypeVar("T")


def _build_boundary_query(
    *,
    category_a_name: str,
    category_a_features: tuple[str, ...],
    category_b_name: str,
    category_b_features: tuple[str, ...],
) -> str:
    """把双方真实类名和各自边界特征拼成 BM25、向量化及 Rerank 共用查询。"""
    a_text = "；".join(category_a_features)
    b_text = "；".join(category_b_features)
    return f"{category_a_name}：{a_text}\n{category_b_name}：{b_text}"


def _find_done_boundary(
    work_item: ProductCategoryClassificationWorkItem,
    category_a_id: UUID,
    category_b_id: UUID,
) -> CategoryBoundary | None:
    expected_pair = frozenset((category_a_id, category_b_id))
    for boundary in work_item.boundaries:
        if (
            frozenset((boundary.category_a_id, boundary.category_b_id)) == expected_pair
            and boundary.status is BoundaryStatus.DONE
            and boundary.category_a_features
            and boundary.category_b_features
        ):
            return boundary
    return None


class ClassifyProductCategoryHandler:
    """按固定决策顺序完成五路评分、边界 RAG 和严格二选一消歧。"""

    def __init__(
        self,
        *,
        repository: ProductCategoryClassificationRepository,
        category_retriever: ProductCategoryRetriever,
        semantic_retriever: ProductSemanticRetriever,
        embedding_client: EmbeddingClient,
        reranker: Reranker,
        disambiguator: ProductCategoryDisambiguator,
        weights: dict[ProductProfileAspect, Decimal] | None = None,
        score_threshold: Decimal = Decimal("0.60"),
        ambiguity_margin: Decimal = Decimal("0.05"),
        retrieval_top_k: int = 10,
        rerank_top_n: int = 5,
        vector_min_similarity: float = 0.30,
        rerank_min_score: float = 0.20,
    ) -> None:
        if retrieval_top_k <= 0 or rerank_top_n <= 0 or rerank_top_n > retrieval_top_k:
            raise ValueError("category RAG top-k configuration is invalid")
        if not -1 <= vector_min_similarity <= 1:
            raise ValueError("category RAG vector threshold is invalid")
        if not 0 <= rerank_min_score <= 1:
            raise ValueError("category RAG rerank threshold is invalid")
        self._repository = repository
        self._category_retriever = category_retriever
        self._semantic_retriever = semantic_retriever
        self._embedding_client = embedding_client
        self._reranker = reranker
        self._disambiguator = disambiguator
        self._weights = weights or dict(DEFAULT_CATEGORY_SCORE_WEIGHTS)
        self._score_threshold = score_threshold
        self._ambiguity_margin = ambiguity_margin
        self._retrieval_top_k = retrieval_top_k
        self._rerank_top_n = rerank_top_n
        self._vector_min_similarity = vector_min_similarity
        self._rerank_min_score = rerank_min_score

    async def handle(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        *,
        worker_id: str,
    ) -> ProductCategoryClassificationAnalysis:
        if any(not feature.has_content for feature in work_item.product_profile.features):
            return await self._repository.require_human_review(
                work_item,
                worker_id,
                ProductCategoryHumanReviewReason.INCOMPLETE_PRODUCT_PROFILE,
            )

        vectors = await self._stage(
            work_item,
            worker_id,
            ProductCategoryFailureStage.PROFILE_VECTOR_LOAD,
            self._category_retriever.load_product_profile_vectors(
                product_id=work_item.analysis.product_id,
                expected_embeddings=work_item.product_profile_embeddings,
            ),
        )
        similarities = await self._stage(
            work_item,
            worker_id,
            ProductCategoryFailureStage.CATEGORY_RETRIEVAL,
            self._category_retriever.retrieve_category_similarities(
                query_vectors=vectors,
                expected_vectors=work_item.category_vectors,
            ),
        )
        scores = calculate_category_scores(similarities, weights=self._weights)
        scoring = decide_scoring_route(
            scores,
            score_threshold=self._score_threshold,
            ambiguity_margin=self._ambiguity_margin,
        )
        if scoring.route is CategoryScoringRoute.HUMAN_REVIEW_LOW_SCORE:
            return await self._save_unknown_run(
                work_item,
                worker_id,
                scores=scores,
                scoring=scoring,
                reason=ProductCategoryHumanReviewReason.LOW_SCORE,
            )
        if scoring.route is CategoryScoringRoute.DIRECT_TOP1:
            return await self._repository.save_machine_run(
                work_item,
                worker_id,
                self._run_data(
                    scores=scores,
                    scoring=scoring,
                    decision=ProductCategoryDecision.CATEGORY,
                    category_id=scoring.top1.category_id,
                    source=ProductCategoryDecisionSource.KNN_TOP1,
                ),
            )

        boundary = _find_done_boundary(
            work_item,
            scoring.top1.category_id,
            scoring.top2.category_id,
        )
        if boundary is None:
            return await self._save_unknown_run(
                work_item,
                worker_id,
                scores=scores,
                scoring=scoring,
                reason=ProductCategoryHumanReviewReason.MISSING_BOUNDARY,
            )
        category_names = {
            scoring.top1.category_id: scoring.top1.category_name,
            scoring.top2.category_id: scoring.top2.category_name,
        }
        category_a_name = category_names[boundary.category_a_id]
        category_b_name = category_names[boundary.category_b_id]
        query = _build_boundary_query(
            category_a_name=category_a_name,
            category_a_features=boundary.category_a_features,
            category_b_name=category_b_name,
            category_b_features=boundary.category_b_features,
        )
        query_vectors = await self._stage(
            work_item,
            worker_id,
            ProductCategoryFailureStage.RAG_RETRIEVAL,
            self._embedding_client.embed_texts((query,)),
        )
        if len(query_vectors) != 1:
            await self._fail(
                work_item,
                worker_id,
                ProductCategoryFailureStage.RAG_RETRIEVAL,
                ValueError("embedding response count is invalid"),
            )
        candidates = await self._stage(
            work_item,
            worker_id,
            ProductCategoryFailureStage.RAG_RETRIEVAL,
            self._semantic_retriever.hybrid_retrieve(
                product_id=work_item.analysis.product_id,
                expected_documents=work_item.semantic_texts,
                bm25_query=query,
                vector_query=query,
                query_vector=query_vectors[0],
                top_k=self._retrieval_top_k,
                vector_min_similarity=self._vector_min_similarity,
            ),
        )
        reranked, evidence = await self._rerank_evidence(
            work_item,
            worker_id,
            query=query,
            candidates=candidates,
        )
        if not reranked:
            return await self._save_unknown_run(
                work_item,
                worker_id,
                scores=scores,
                scoring=scoring,
                reason=ProductCategoryHumanReviewReason.INSUFFICIENT_RAG_EVIDENCE,
                boundary=boundary,
            )
        llm_output = await self._stage(
            work_item,
            worker_id,
            ProductCategoryFailureStage.LLM,
            self._disambiguator.disambiguate(
                product_name=work_item.product_profile.product.name,
                product_model=work_item.product_profile.product.model,
                category_a_name=category_a_name,
                category_a_features=boundary.category_a_features,
                category_b_name=category_b_name,
                category_b_features=boundary.category_b_features,
                candidates=reranked,
            ),
        )
        if llm_output.decision == PRODUCT_CATEGORY_UNKNOWN_OUTPUT:
            decision = ProductCategoryDecision.UNKNOWN
            category_id = None
            source = None
            review_reason = ProductCategoryHumanReviewReason.LLM_UNKNOWN
        else:
            id_by_name = {value: key for key, value in category_names.items()}
            decision = ProductCategoryDecision.CATEGORY
            category_id = id_by_name[llm_output.decision]
            source = ProductCategoryDecisionSource.BOUNDARY_LLM
            review_reason = None
        data = self._run_data(
            scores=scores,
            scoring=scoring,
            decision=decision,
            category_id=category_id,
            source=source,
            review_reason=review_reason,
            boundary=boundary,
            evidence=evidence,
            llm_decision=llm_output.decision,
        )
        return await self._repository.save_machine_run(work_item, worker_id, data)

    async def _rerank_evidence(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        *,
        query: str,
        candidates: tuple[ProductSemanticCandidate, ...],
    ) -> tuple[tuple[ProductSemanticCandidate, ...], tuple[ProductCategoryRagEvidence, ...]]:
        if not candidates:
            return (), ()
        results = await self._stage(
            work_item,
            worker_id,
            ProductCategoryFailureStage.RERANK,
            self._reranker.rerank(
                query=query,
                documents=tuple(item.semantic_text for item in candidates),
                top_n=min(self._rerank_top_n, len(candidates)),
            ),
        )
        selected: list[ProductSemanticCandidate] = []
        evidence: list[ProductCategoryRagEvidence] = []
        used_indices: set[int] = set()
        for result in results:
            if result.score < self._rerank_min_score:
                continue
            if result.index >= len(candidates) or result.index in used_indices:
                await self._fail(
                    work_item,
                    worker_id,
                    ProductCategoryFailureStage.RERANK,
                    ValueError("rerank response index is invalid"),
                )
            used_indices.add(result.index)
            candidate = candidates[result.index]
            selected.append(candidate)
            evidence.append(
                ProductCategoryRagEvidence(
                    document_id=candidate.document_id,
                    sequence_no=candidate.sequence_no,
                    source_hash=candidate.source_hash,
                    bm25_score=candidate.bm25_score,
                    vector_similarity=candidate.vector_similarity,
                    rerank_score=result.score,
                )
            )
        return tuple(selected), tuple(evidence)

    def _run_data(
        self,
        *,
        scores: tuple[CategoryScore, ...],
        scoring: CategoryScoringDecision,
        decision: ProductCategoryDecision,
        category_id: UUID | None,
        source: ProductCategoryDecisionSource | None,
        review_reason: ProductCategoryHumanReviewReason | None = None,
        boundary: CategoryBoundary | None = None,
        evidence: tuple[ProductCategoryRagEvidence, ...] = (),
        llm_decision: str | None = None,
    ) -> ProductCategoryMachineRunData:
        """集中构造运行快照，保证所有决策路径保存相同权重和阈值。"""
        return ProductCategoryMachineRunData(
            scoring=scoring,
            scores=scores,
            weights=self._weights,
            score_threshold=self._score_threshold,
            ambiguity_margin=self._ambiguity_margin,
            machine_decision=decision,
            machine_category_id=category_id,
            decision_source=source,
            review_reason=review_reason,
            boundary=boundary,
            rag_evidence=evidence,
            llm_decision=llm_decision,
            llm_model=self._disambiguator.model_name if llm_decision is not None else None,
            prompt_version=(
                PRODUCT_CATEGORY_DISAMBIGUATION_PROMPT_VERSION
                if llm_decision is not None
                else None
            ),
        )

    async def _save_unknown_run(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        *,
        scores: tuple[CategoryScore, ...],
        scoring: CategoryScoringDecision,
        reason: ProductCategoryHumanReviewReason,
        boundary: CategoryBoundary | None = None,
    ) -> ProductCategoryClassificationAnalysis:
        return await self._repository.save_machine_run(
            work_item,
            worker_id,
            self._run_data(
                scores=scores,
                scoring=scoring,
                decision=ProductCategoryDecision.UNKNOWN,
                category_id=None,
                source=None,
                review_reason=reason,
                boundary=boundary,
            ),
        )

    async def _stage(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        stage: ProductCategoryFailureStage,
        operation: Awaitable[T],
    ) -> T:
        try:
            return await operation
        except Exception as error:
            await self._fail(work_item, worker_id, stage, error)

    async def _fail(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        stage: ProductCategoryFailureStage,
        error: Exception,
    ) -> Never:
        await self._repository.mark_failed(
            work_item,
            worker_id,
            stage=stage,
            error_code=type(error).__name__[:128],
        )
        raise error


class GetProductCategoryClassificationHandler:
    def __init__(self, repository: ProductCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, product_id: UUID) -> ProductCategoryClassificationAnalysis | None:
        return await self._repository.get_by_product_id(product_id)


class GetProductCategoryClassificationHistoryHandler:
    def __init__(self, repository: ProductCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, product_id: UUID, *, limit: int, before_run_number: int | None = None) -> tuple[tuple[ProductCategoryClassificationRun, ...], tuple[ProductCategoryHumanReview, ...]] | None:
        analysis = await self._repository.get_by_product_id(product_id)
        if analysis is None:
            return None
        return await self._repository.list_history(
            analysis.id,
            limit=limit,
            before_run_number=before_run_number,
        )


class ReviewProductCategoryClassificationHandler:
    def __init__(self, repository: ProductCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, product_id: UUID, *, analysis_version: int, decision: ProductCategoryDecision, category_id: UUID | None) -> ProductCategoryClassificationAnalysis | None:
        analysis = await self._repository.get_by_product_id(product_id)
        if analysis is None:
            return None
        return await self._repository.save_human_review(
            analysis.id,
            expected_version=analysis_version,
            decision=decision,
            category_id=category_id,
        )


class RetryProductCategoryClassificationHandler:
    def __init__(self, repository: ProductCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, product_id: UUID) -> ProductCategoryClassificationAnalysis | None:
        analysis = await self._repository.get_by_product_id(product_id)
        if analysis is None:
            return None
        return await self._repository.retry_failed(analysis.id)
