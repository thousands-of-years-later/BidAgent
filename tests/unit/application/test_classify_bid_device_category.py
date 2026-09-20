from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from app.agents.bid_device_category_classification_output_schemas import (
    BidDeviceCategoryAgentOutput,
    BidDeviceSemanticFeatureMappingOutput,
)
from app.application.classify_bid_device_category import (
    ClassifyBidDeviceCategoryHandler,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAnalysis,
    BidDeviceCategoryAspectSimilarity,
    BidDeviceCategoryCandidate,
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryDecisionSource,
    BidDeviceCategoryReviewReason,
    BidDeviceCategoryVectorReference,
    BidDeviceCategoryWorkItem,
)
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
)
from app.domain.category_profile import CategorySemanticAspect


NOW = datetime(2026, 9, 3, tzinfo=UTC)
DEVICE_ID = UUID("00000000-0000-0000-0000-000000000010")
FACT_ID = UUID("00000000-0000-0000-0000-000000000011")
CATEGORY_A_ID = UUID("00000000-0000-0000-0000-000000000021")
CATEGORY_B_ID = UUID("00000000-0000-0000-0000-000000000022")
WEIGHTS = {
    CategorySemanticAspect.功能: Decimal("0.30"),
    CategorySemanticAspect.用途: Decimal("0.25"),
    CategorySemanticAspect.适用场景: Decimal("0.15"),
    CategorySemanticAspect.适用对象: Decimal("0.10"),
    CategorySemanticAspect.核心技术: Decimal("0.20"),
}


def _source_ref() -> TenderSourceReference:
    return TenderSourceReference(block_id="block-1", source_pointer="/blocks/0")


def _device(name: str) -> TenderDevice:
    return TenderDevice(
        id=DEVICE_ID,
        extraction_id=UUID(int=30),
        name=name,
        sequence_no=1,
        source_refs=(_source_ref(),),
        fact_count=1,
    )


def _fact(*, status: BidDeviceFactStatus = BidDeviceFactStatus.CONFIRMED) -> TenderDeviceFact:
    return TenderDeviceFact(
        id=FACT_ID,
        device_id=DEVICE_ID,
        sequence_no=1,
        kind=BidDeviceFactKind.KEY_VALUE,
        key_text="功能",
        value_text="支持十二导联同步采集",
        fact_status=status,
        extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
        source_refs=(_source_ref(),),
    )


def _categories(*, name_match: bool = False) -> tuple[BidDeviceCategoryCandidate, ...]:
    return (
        BidDeviceCategoryCandidate(
            category_id=CATEGORY_A_ID,
            category_name="心电采集终端",
            keywords=("数字心电图机",) if name_match else (),
            semantics={aspect: f"类别A{aspect.value}" for aspect in CategorySemanticAspect},
        ),
        BidDeviceCategoryCandidate(
            category_id=CATEGORY_B_ID,
            category_name="动态监测设备与系统",
            semantics={aspect: f"类别B{aspect.value}" for aspect in CategorySemanticAspect},
        ),
    )


def _work_item(*, name_match: bool = False, conflict_fact: bool = False) -> BidDeviceCategoryWorkItem:
    categories = _categories(name_match=name_match)
    return BidDeviceCategoryWorkItem(
        analysis=BidDeviceCategoryAnalysis(
            id=UUID(int=40),
            device_id=DEVICE_ID,
            status=BidDeviceCategoryClassificationStatus.RUNNING,
            version=2,
            generation=1,
            run_count=0,
            attempt_count=1,
            created_at=NOW,
            updated_at=NOW,
        ),
        device=_device("便携式数字心电图机" if name_match else "测试设备"),
        facts=(
            _fact(
                status=(
                    BidDeviceFactStatus.CONFLICT
                    if conflict_fact
                    else BidDeviceFactStatus.CONFIRMED
                )
            ),
        ),
        categories=categories,
        category_vectors=tuple(
            BidDeviceCategoryVectorReference(
                category_id=category.category_id,
                category_name=category.category_name,
                aspect=aspect,
                source_hash="a" * 64,
                generation=1,
                model_name="text-embedding-v4",
                dimension=1024,
            )
            for category in categories
            for aspect in CategorySemanticAspect
        ),
        device_input_fingerprint="b" * 64,
        taxonomy_fingerprint="c" * 64,
        claimed_at=NOW,
    )


class FakeRepository:
    def __init__(self) -> None:
        self.saved = None
        self.failed = None

    async def save_machine_run(self, work_item, worker_id, data):
        self.saved = data
        return work_item.analysis

    async def mark_failed(self, work_item, worker_id, *, stage, error_code):
        self.failed = (stage, error_code)
        return work_item.analysis


class FakeMapper:
    model_name = "mapper-test"

    def __init__(self) -> None:
        self.calls = 0

    async def map_features(self, *, device_name, facts):
        self.calls += 1
        return BidDeviceSemanticFeatureMappingOutput.model_validate(
            {"features": [{"aspect": "功能", "fact_ids": [str(FACT_ID)]}]}
        )


class FakeEmbedding:
    def __init__(self) -> None:
        self.calls = 0

    async def embed_texts(self, texts):
        self.calls += 1
        return tuple((0.1,) for _ in texts)


class FakeRetriever:
    def __init__(self, top1: str = "0.80", top2: str = "0.70") -> None:
        self.top1 = Decimal(top1)
        self.top2 = Decimal(top2)
        self.calls = 0

    async def retrieve_bid_device_category_similarities(self, *, query_vectors, expected_vectors):
        self.calls += 1
        assert set(query_vectors) == {CategorySemanticAspect.功能}
        return (
            BidDeviceCategoryAspectSimilarity(
                category_id=CATEGORY_A_ID,
                category_name="心电采集终端",
                aspect=CategorySemanticAspect.功能,
                cosine_similarity=self.top1,
            ),
            BidDeviceCategoryAspectSimilarity(
                category_id=CATEGORY_B_ID,
                category_name="动态监测设备与系统",
                aspect=CategorySemanticAspect.功能,
                cosine_similarity=self.top2,
            ),
        )


class FakeDisambiguator:
    model_name = "classifier-test"

    def __init__(self, decision: BidDeviceCategoryDecision = BidDeviceCategoryDecision.CATEGORY) -> None:
        self.decision = decision
        self.calls = 0

    async def disambiguate(self, **kwargs):
        self.calls += 1
        if self.decision is BidDeviceCategoryDecision.CATEGORY:
            return BidDeviceCategoryAgentOutput(
                decision=self.decision,
                category_id=CATEGORY_B_ID,
                evidence_fact_ids=(FACT_ID,),
                matched_aspects=(CategorySemanticAspect.功能,),
            )
        return BidDeviceCategoryAgentOutput(
            decision=BidDeviceCategoryDecision.UNKNOWN,
            review_reason=BidDeviceCategoryReviewReason.LLM_UNKNOWN,
        )


def _handler(repository, mapper, embedding, retriever, disambiguator):
    return ClassifyBidDeviceCategoryHandler(
        repository=repository,
        semantic_mapper=mapper,
        embedding_client=embedding,
        category_retriever=retriever,
        disambiguator=disambiguator,
        weights=WEIGHTS,
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
        expected_category_count=2,
    )


@pytest.mark.asyncio
async def test_unique_name_match_skips_all_remote_services() -> None:
    repository = FakeRepository()
    mapper = FakeMapper()
    embedding = FakeEmbedding()
    retriever = FakeRetriever()
    disambiguator = FakeDisambiguator()

    await _handler(repository, mapper, embedding, retriever, disambiguator).handle(
        _work_item(name_match=True), worker_id="worker"
    )

    assert repository.saved.machine_category_id == CATEGORY_A_ID
    assert repository.saved.decision_source is BidDeviceCategoryDecisionSource.NAME_MATCH
    assert mapper.calls == embedding.calls == retriever.calls == disambiguator.calls == 0


@pytest.mark.asyncio
async def test_sparse_knn_large_gap_assigns_top_one_without_llm() -> None:
    repository = FakeRepository()
    mapper = FakeMapper()
    embedding = FakeEmbedding()
    retriever = FakeRetriever("0.80", "0.70")
    disambiguator = FakeDisambiguator()

    await _handler(repository, mapper, embedding, retriever, disambiguator).handle(
        _work_item(), worker_id="worker"
    )

    assert repository.saved.machine_category_id == CATEGORY_A_ID
    assert repository.saved.decision_source is BidDeviceCategoryDecisionSource.KNN_TOP1
    assert repository.saved.semantic_features[0].fact_ids == (FACT_ID,)
    assert disambiguator.calls == 0


@pytest.mark.asyncio
async def test_sparse_knn_low_score_routes_to_human_review() -> None:
    repository = FakeRepository()
    disambiguator = FakeDisambiguator()

    await _handler(
        repository,
        FakeMapper(),
        FakeEmbedding(),
        FakeRetriever("0.59", "0.40"),
        disambiguator,
    ).handle(_work_item(), worker_id="worker")

    assert repository.saved.machine_decision is BidDeviceCategoryDecision.UNKNOWN
    assert repository.saved.review_reason is BidDeviceCategoryReviewReason.LOW_SCORE
    assert disambiguator.calls == 0


@pytest.mark.asyncio
async def test_close_scores_call_llm_and_accept_only_top_two_category() -> None:
    repository = FakeRepository()
    disambiguator = FakeDisambiguator()

    await _handler(
        repository,
        FakeMapper(),
        FakeEmbedding(),
        FakeRetriever("0.80", "0.77"),
        disambiguator,
    ).handle(_work_item(), worker_id="worker")

    assert disambiguator.calls == 1
    assert repository.saved.machine_category_id == CATEGORY_B_ID
    assert repository.saved.decision_source is BidDeviceCategoryDecisionSource.LLM_DISAMBIGUATION


@pytest.mark.asyncio
async def test_only_conflicting_facts_routes_to_human_without_llm() -> None:
    repository = FakeRepository()
    mapper = FakeMapper()
    disambiguator = FakeDisambiguator()

    await _handler(
        repository,
        mapper,
        FakeEmbedding(),
        FakeRetriever(),
        disambiguator,
    ).handle(_work_item(conflict_fact=True), worker_id="worker")

    assert repository.saved.review_reason is BidDeviceCategoryReviewReason.NO_SEMANTIC_FEATURE
    assert mapper.calls == disambiguator.calls == 0
