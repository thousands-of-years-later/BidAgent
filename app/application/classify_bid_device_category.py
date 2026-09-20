from __future__ import annotations

from decimal import Decimal
from typing import Awaitable, Never, TypeVar

from app.application.ports.bid_device_category_agent import BidDeviceCategoryAgent
from app.application.ports.bid_device_category_classification_repository import (
    BidDeviceCategoryClassificationRepository,
)
from app.application.ports.bid_device_category_retriever import (
    BidDeviceCategoryRetriever,
)
from app.application.ports.bid_device_semantic_feature_mapper import (
    BidDeviceSemanticFeatureMapper,
)
from app.application.ports.embedding_client import EmbeddingClient
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryDecisionSource,
    BidDeviceCategoryFailureStage,
    BidDeviceCategoryMachineRunData,
    BidDeviceCategoryReviewReason,
    BidDeviceCategoryScoringRoute,
    BidDeviceCategoryWorkItem,
    BidDeviceSemanticFeature,
    calculate_sparse_category_scores,
    decide_bid_device_category_scoring_route,
    resolve_device_category_by_name,
)
from app.domain.bid_device_library import BidDeviceFactStatus, TenderDeviceFact
from app.domain.category_profile import CategorySemanticAspect


T = TypeVar("T")


class ClassifyBidDeviceCategoryHandler:
    """按名称、稀疏同语义 KNN、LLM 消歧的固定顺序完成设备归类。"""

    def __init__(
        self,
        *,
        repository: BidDeviceCategoryClassificationRepository,
        semantic_mapper: BidDeviceSemanticFeatureMapper,
        embedding_client: EmbeddingClient,
        category_retriever: BidDeviceCategoryRetriever,
        disambiguator: BidDeviceCategoryAgent,
        weights: dict[CategorySemanticAspect, Decimal],
        score_threshold: Decimal,
        ambiguity_margin: Decimal,
        expected_category_count: int,
    ) -> None:
        if expected_category_count <= 1:
            raise ValueError("device classifier requires at least two categories")
        self._repository = repository
        self._semantic_mapper = semantic_mapper
        self._embedding_client = embedding_client
        self._category_retriever = category_retriever
        self._disambiguator = disambiguator
        self._weights = weights
        self._score_threshold = score_threshold
        self._ambiguity_margin = ambiguity_margin
        self._expected_category_count = expected_category_count

    async def handle(
        self,
        work_item: BidDeviceCategoryWorkItem,
        *,
        worker_id: str,
    ):
        name_resolution = resolve_device_category_by_name(
            work_item.device.name,
            work_item.categories,
        )
        if name_resolution.category_id is not None:
            return await self._repository.save_machine_run(
                work_item,
                worker_id,
                self._run_data(
                    name_resolution=name_resolution,
                    decision=BidDeviceCategoryDecision.CATEGORY,
                    category_id=name_resolution.category_id,
                    source=BidDeviceCategoryDecisionSource.NAME_MATCH,
                ),
            )

        # 冲突事实保留在权威设备库和指纹中，但不能单独支撑确定分类。
        confirmed_facts = tuple(
            fact
            for fact in work_item.facts
            if fact.fact_status is BidDeviceFactStatus.CONFIRMED
        )
        if not confirmed_facts:
            return await self._save_unknown(
                work_item,
                worker_id,
                name_resolution=name_resolution,
                reason=BidDeviceCategoryReviewReason.NO_SEMANTIC_FEATURE,
            )

        mapping = await self._stage(
            work_item,
            worker_id,
            BidDeviceCategoryFailureStage.FEATURE_MAPPING,
            self._semantic_mapper.map_features(
                device_name=work_item.device.name,
                facts=confirmed_facts,
            ),
        )
        try:
            semantic_features = self._build_semantic_features(mapping.features, confirmed_facts)
        except Exception as error:
            await self._fail(
                work_item,
                worker_id,
                BidDeviceCategoryFailureStage.FEATURE_MAPPING,
                error,
            )
        if not semantic_features:
            return await self._save_unknown(
                work_item,
                worker_id,
                name_resolution=name_resolution,
                reason=BidDeviceCategoryReviewReason.NO_SEMANTIC_FEATURE,
                semantic_mapper_model=self._semantic_mapper.model_name,
            )

        vectors = await self._stage(
            work_item,
            worker_id,
            BidDeviceCategoryFailureStage.EMBEDDING,
            self._embedding_client.embed_texts(
                tuple(feature.source_text for feature in semantic_features)
            ),
        )
        if len(vectors) != len(semantic_features):
            await self._fail(
                work_item,
                worker_id,
                BidDeviceCategoryFailureStage.EMBEDDING,
                ValueError("embedding response count is invalid"),
            )
        query_vectors = {
            feature.aspect: vector
            for feature, vector in zip(semantic_features, vectors, strict=True)
        }
        present_aspects = tuple(feature.aspect for feature in semantic_features)
        expected_vectors = tuple(
            item
            for item in work_item.category_vectors
            if item.aspect in present_aspects
        )
        similarities = await self._stage(
            work_item,
            worker_id,
            BidDeviceCategoryFailureStage.CATEGORY_RETRIEVAL,
            self._category_retriever.retrieve_bid_device_category_similarities(
                query_vectors=query_vectors,
                expected_vectors=expected_vectors,
            ),
        )
        try:
            scores = calculate_sparse_category_scores(
                similarities,
                present_aspects=present_aspects,
                weights=self._weights,
                expected_category_count=self._expected_category_count,
            )
            scoring = decide_bid_device_category_scoring_route(
                scores,
                score_threshold=self._score_threshold,
                ambiguity_margin=self._ambiguity_margin,
            )
        except Exception as error:
            await self._fail(
                work_item,
                worker_id,
                BidDeviceCategoryFailureStage.CATEGORY_RETRIEVAL,
                error,
            )

        common = {
            "name_resolution": name_resolution,
            "semantic_features": semantic_features,
            "scores": scores,
            "scoring": scoring,
            "semantic_mapper_model": self._semantic_mapper.model_name,
        }
        if scoring.route is BidDeviceCategoryScoringRoute.HUMAN_REVIEW_LOW_SCORE:
            return await self._save_unknown(
                work_item,
                worker_id,
                reason=BidDeviceCategoryReviewReason.LOW_SCORE,
                **common,
            )
        if scoring.route is BidDeviceCategoryScoringRoute.DIRECT_TOP1:
            return await self._repository.save_machine_run(
                work_item,
                worker_id,
                self._run_data(
                    decision=BidDeviceCategoryDecision.CATEGORY,
                    category_id=scoring.top1.category_id,
                    source=BidDeviceCategoryDecisionSource.KNN_TOP1,
                    **common,
                ),
            )

        categories_by_id = {
            category.category_id: category for category in work_item.categories
        }
        llm_output = await self._stage(
            work_item,
            worker_id,
            BidDeviceCategoryFailureStage.LLM,
            self._disambiguator.disambiguate(
                device_name=work_item.device.name,
                semantic_features=semantic_features,
                category_a=categories_by_id[scoring.top1.category_id],
                category_b=categories_by_id[scoring.top2.category_id],
                scoring=scoring,
            ),
        )
        try:
            self._validate_llm_output(
                llm_output,
                semantic_features=semantic_features,
                candidate_ids={scoring.top1.category_id, scoring.top2.category_id},
            )
        except Exception as error:
            await self._fail(
                work_item,
                worker_id,
                BidDeviceCategoryFailureStage.LLM,
                error,
            )

        if llm_output.decision is BidDeviceCategoryDecision.UNKNOWN:
            return await self._save_unknown(
                work_item,
                worker_id,
                reason=llm_output.review_reason or BidDeviceCategoryReviewReason.LLM_UNKNOWN,
                disambiguator_model=self._disambiguator.model_name,
                **common,
            )
        return await self._repository.save_machine_run(
            work_item,
            worker_id,
            self._run_data(
                decision=BidDeviceCategoryDecision.CATEGORY,
                category_id=llm_output.category_id,
                source=BidDeviceCategoryDecisionSource.LLM_DISAMBIGUATION,
                evidence_fact_ids=llm_output.evidence_fact_ids,
                matched_aspects=llm_output.matched_aspects,
                disambiguator_model=self._disambiguator.model_name,
                **common,
            ),
        )

    @staticmethod
    def _build_semantic_features(
        mappings,
        facts: tuple[TenderDeviceFact, ...],
    ) -> tuple[BidDeviceSemanticFeature, ...]:
        facts_by_id = {fact.id: fact for fact in facts}
        features: list[BidDeviceSemanticFeature] = []
        for mapping in mappings:
            if not set(mapping.fact_ids).issubset(facts_by_id):
                raise ValueError("semantic mapping references a fact outside the whitelist")
            ordered_facts = tuple(
                sorted(
                    (facts_by_id[fact_id] for fact_id in mapping.fact_ids),
                    key=lambda item: item.sequence_no,
                )
            )
            features.append(
                BidDeviceSemanticFeature(
                    aspect=mapping.aspect,
                    fact_ids=tuple(item.id for item in ordered_facts),
                    source_text="\n".join(item.fact_text for item in ordered_facts),
                )
            )
        return tuple(sorted(features, key=lambda item: item.aspect.value))

    @staticmethod
    def _validate_llm_output(
        output,
        *,
        semantic_features: tuple[BidDeviceSemanticFeature, ...],
        candidate_ids,
    ) -> None:
        if (
            output.decision is BidDeviceCategoryDecision.CATEGORY
            and output.category_id not in candidate_ids
        ):
            raise ValueError("LLM category decision is outside the Top2 whitelist")
        allowed_fact_ids = {
            fact_id for feature in semantic_features for fact_id in feature.fact_ids
        }
        allowed_aspects = {feature.aspect for feature in semantic_features}
        if not set(output.evidence_fact_ids).issubset(allowed_fact_ids):
            raise ValueError("LLM evidence references a fact outside the whitelist")
        if not set(output.matched_aspects).issubset(allowed_aspects):
            raise ValueError("LLM output references an absent semantic aspect")

    def _run_data(
        self,
        *,
        name_resolution,
        decision: BidDeviceCategoryDecision,
        category_id,
        source: BidDeviceCategoryDecisionSource | None,
        reason: BidDeviceCategoryReviewReason | None = None,
        semantic_features=(),
        scores=(),
        scoring=None,
        evidence_fact_ids=(),
        matched_aspects=(),
        semantic_mapper_model=None,
        disambiguator_model=None,
    ) -> BidDeviceCategoryMachineRunData:
        return BidDeviceCategoryMachineRunData(
            name_resolution=name_resolution,
            semantic_features=semantic_features,
            scores=scores,
            scoring=scoring,
            weights=self._weights,
            score_threshold=self._score_threshold,
            ambiguity_margin=self._ambiguity_margin,
            machine_decision=decision,
            machine_category_id=category_id,
            decision_source=source,
            review_reason=reason,
            evidence_fact_ids=evidence_fact_ids,
            matched_aspects=matched_aspects,
            semantic_mapper_model=semantic_mapper_model,
            disambiguator_model=disambiguator_model,
        )

    async def _save_unknown(
        self,
        work_item,
        worker_id,
        *,
        reason,
        name_resolution,
        **kwargs,
    ):
        return await self._repository.save_machine_run(
            work_item,
            worker_id,
            self._run_data(
                name_resolution=name_resolution,
                decision=BidDeviceCategoryDecision.UNKNOWN,
                category_id=None,
                source=None,
                reason=reason,
                **kwargs,
            ),
        )

    async def _stage(
        self,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
        stage: BidDeviceCategoryFailureStage,
        operation: Awaitable[T],
    ) -> T:
        try:
            return await operation
        except Exception as error:
            await self._fail(work_item, worker_id, stage, error)

    async def _fail(
        self,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
        stage: BidDeviceCategoryFailureStage,
        error: Exception,
    ) -> Never:
        await self._repository.mark_failed(
            work_item,
            worker_id,
            stage=stage,
            # 持久化适配器负责按数据库契约裁剪错误类型；应用层不依赖表字段长度。
            error_code=type(error).__name__,
        )
        raise error


class GetBidDeviceCategoryClassificationHandler:
    def __init__(self, repository: BidDeviceCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, document_id, device_id):
        return await self._repository.get_by_document_and_device(
            document_id,
            device_id,
        )


class ListBidDeviceCategoryClassificationsHandler:
    def __init__(self, repository: BidDeviceCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, document_id, *, offset: int, limit: int):
        return await self._repository.list_by_document(
            document_id, offset=offset, limit=limit
        )


class GetBidDeviceCategoryClassificationHistoryHandler:
    def __init__(self, repository: BidDeviceCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, document_id, device_id, *, limit: int):
        analysis = await self._repository.get_by_document_and_device(
            document_id,
            device_id,
        )
        if analysis is None:
            return None
        runs, reviews = await self._repository.list_history(
            analysis.id,
            limit=limit,
        )
        return analysis, runs, reviews


class ReviewBidDeviceCategoryClassificationHandler:
    def __init__(self, repository: BidDeviceCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(
        self,
        document_id,
        device_id,
        *,
        analysis_version: int,
        decision: BidDeviceCategoryDecision,
        category_id,
    ):
        analysis = await self._repository.get_by_document_and_device(
            document_id,
            device_id,
        )
        if analysis is None:
            return None
        return await self._repository.save_human_review(
            analysis.id,
            expected_version=analysis_version,
            decision=decision,
            category_id=category_id,
        )


class RetryBidDeviceCategoryClassificationHandler:
    def __init__(self, repository: BidDeviceCategoryClassificationRepository) -> None:
        self._repository = repository

    async def handle(self, document_id, device_id):
        analysis = await self._repository.get_by_document_and_device(
            document_id,
            device_id,
        )
        if analysis is None:
            return None
        return await self._repository.retry_failed(analysis.id)
