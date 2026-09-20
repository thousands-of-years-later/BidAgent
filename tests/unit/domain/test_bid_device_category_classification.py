from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAspectSimilarity,
    BidDeviceCategoryCandidate,
    BidDeviceCategoryScoringRoute,
    calculate_sparse_category_scores,
    decide_bid_device_category_scoring_route,
    resolve_device_category_by_name,
)
from app.domain.category_profile import CategorySemanticAspect


CATEGORY_A_ID = UUID("00000000-0000-0000-0000-000000000001")
CATEGORY_B_ID = UUID("00000000-0000-0000-0000-000000000002")


def _candidate(
    category_id: UUID,
    name: str,
    *,
    keywords: tuple[str, ...] = (),
    search_boost_terms: tuple[str, ...] = (),
) -> BidDeviceCategoryCandidate:
    return BidDeviceCategoryCandidate(
        category_id=category_id,
        category_name=name,
        keywords=keywords,
        search_boost_terms=search_boost_terms,
        semantics={},
    )


def test_name_resolution_selects_the_unique_longest_database_term() -> None:
    result = resolve_device_category_by_name(
        "便携式数字心电图机",
        (
            _candidate(
                CATEGORY_A_ID,
                "心电采集终端",
                keywords=("数字心电图机",),
            ),
            _candidate(
                CATEGORY_B_ID,
                "动态监测设备与系统",
                keywords=("心电",),
            ),
        ),
    )

    assert result.category_id == CATEGORY_A_ID
    assert result.category_name == "心电采集终端"
    assert result.matched_term == "数字心电图机"
    assert len(result.matches) == 2


def test_name_resolution_normalizes_case_width_and_whitespace() -> None:
    result = resolve_device_category_by_name(
        "CARDIOCARE   Ｈ１２００动态记录器",
        (
            _candidate(
                CATEGORY_A_ID,
                "动态监测设备与系统",
                search_boost_terms=("CardioCare H1200",),
            ),
            _candidate(CATEGORY_B_ID, "心电采集终端"),
        ),
    )

    assert result.category_id == CATEGORY_A_ID
    assert result.matched_term == "cardiocare h1200"


def test_name_resolution_keeps_cross_category_tie_unresolved() -> None:
    result = resolve_device_category_by_name(
        "远程心电平台",
        (
            _candidate(
                CATEGORY_A_ID,
                "心电信息化网络平台",
                keywords=("远程心电",),
            ),
            _candidate(
                CATEGORY_B_ID,
                "远程医疗服务体系",
                keywords=("远程心电",),
            ),
        ),
    )

    assert result.category_id is None
    assert {item.category_id for item in result.matches} == {
        CATEGORY_A_ID,
        CATEGORY_B_ID,
    }


def test_sparse_scores_renormalize_only_the_present_aspect_weights() -> None:
    similarities = (
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_A_ID,
            category_name="类别A",
            aspect=CategorySemanticAspect.功能,
            cosine_similarity=Decimal("0.80"),
        ),
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_A_ID,
            category_name="类别A",
            aspect=CategorySemanticAspect.核心技术,
            cosine_similarity=Decimal("0.60"),
        ),
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_B_ID,
            category_name="类别B",
            aspect=CategorySemanticAspect.功能,
            cosine_similarity=Decimal("0.70"),
        ),
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_B_ID,
            category_name="类别B",
            aspect=CategorySemanticAspect.核心技术,
            cosine_similarity=Decimal("0.90"),
        ),
    )

    scores = calculate_sparse_category_scores(
        similarities,
        present_aspects=(
            CategorySemanticAspect.功能,
            CategorySemanticAspect.核心技术,
        ),
        weights={
            CategorySemanticAspect.功能: Decimal("0.30"),
            CategorySemanticAspect.用途: Decimal("0.25"),
            CategorySemanticAspect.适用场景: Decimal("0.15"),
            CategorySemanticAspect.适用对象: Decimal("0.10"),
            CategorySemanticAspect.核心技术: Decimal("0.20"),
        },
        expected_category_count=2,
    )

    assert scores[0].category_id == CATEGORY_B_ID
    assert scores[0].total_score == Decimal("0.780000")
    assert scores[1].total_score == Decimal("0.720000")
    assert {item.aspect for item in scores[0].aspect_scores} == {
        CategorySemanticAspect.功能,
        CategorySemanticAspect.核心技术,
    }
    assert sum(item.normalized_weight for item in scores[0].aspect_scores) == Decimal("1.0")


def test_sparse_scores_reject_a_missing_same_aspect_comparison() -> None:
    similarities = (
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_A_ID,
            category_name="类别A",
            aspect=CategorySemanticAspect.功能,
            cosine_similarity=Decimal("0.80"),
        ),
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_B_ID,
            category_name="类别B",
            aspect=CategorySemanticAspect.功能,
            cosine_similarity=Decimal("0.70"),
        ),
        BidDeviceCategoryAspectSimilarity(
            category_id=CATEGORY_B_ID,
            category_name="类别B",
            aspect=CategorySemanticAspect.核心技术,
            cosine_similarity=Decimal("0.90"),
        ),
    )

    with pytest.raises(ValueError, match="complete same-aspect matrix"):
        calculate_sparse_category_scores(
            similarities,
            present_aspects=(
                CategorySemanticAspect.功能,
                CategorySemanticAspect.核心技术,
            ),
            weights={aspect: Decimal("0.20") for aspect in CategorySemanticAspect},
            expected_category_count=2,
        )


@pytest.mark.parametrize(
    ("top1", "top2", "expected"),
    (
        ("0.59", "0.20", BidDeviceCategoryScoringRoute.HUMAN_REVIEW_LOW_SCORE),
        ("0.80", "0.70", BidDeviceCategoryScoringRoute.DIRECT_TOP1),
        ("0.80", "0.76", BidDeviceCategoryScoringRoute.LLM_DISAMBIGUATION),
    ),
)
def test_sparse_scoring_route_uses_low_score_before_the_top_two_gap(
    top1: str,
    top2: str,
    expected: BidDeviceCategoryScoringRoute,
) -> None:
    scores = calculate_sparse_category_scores(
        (
            BidDeviceCategoryAspectSimilarity(
                category_id=CATEGORY_A_ID,
                category_name="类别A",
                aspect=CategorySemanticAspect.功能,
                cosine_similarity=Decimal(top1),
            ),
            BidDeviceCategoryAspectSimilarity(
                category_id=CATEGORY_B_ID,
                category_name="类别B",
                aspect=CategorySemanticAspect.功能,
                cosine_similarity=Decimal(top2),
            ),
        ),
        present_aspects=(CategorySemanticAspect.功能,),
        weights={aspect: Decimal("0.20") for aspect in CategorySemanticAspect},
        expected_category_count=2,
    )

    decision = decide_bid_device_category_scoring_route(
        scores,
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
    )

    assert decision.route is expected

