from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest

from app.domain.product_category_classification import (
    DEFAULT_CATEGORY_SCORE_WEIGHTS,
    CategoryAspectSimilarity,
    CategoryScoringRoute,
    calculate_category_scores,
    decide_scoring_route,
)
from app.domain.product_profile import ProductProfileAspect


CATEGORY_IDS = tuple(UUID(int=index) for index in range(1, 8))


def _similarities(
    *,
    top_score: Decimal = Decimal("0.70"),
    second_score: Decimal = Decimal("0.60"),
) -> tuple[CategoryAspectSimilarity, ...]:
    """用五个方面相同的 cosine 构造可精确预测的七类输入。"""
    values: list[CategoryAspectSimilarity] = []
    for category_index, category_id in enumerate(CATEGORY_IDS):
        similarity = (
            top_score
            if category_index == 0
            else second_score
            if category_index == 1
            else Decimal("0.10")
        )
        for aspect in ProductProfileAspect:
            values.append(
                CategoryAspectSimilarity(
                    category_id=category_id,
                    category_name=f"类别{category_index + 1}",
                    aspect=aspect,
                    cosine_similarity=similarity,
                )
            )
    return tuple(values)


def test_category_scores_use_five_matching_aspects_and_configured_weights() -> None:
    scores = calculate_category_scores(
        _similarities(),
        weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
        expected_category_count=7,
    )

    assert tuple(DEFAULT_CATEGORY_SCORE_WEIGHTS) == tuple(ProductProfileAspect)
    assert sum(DEFAULT_CATEGORY_SCORE_WEIGHTS.values()) == Decimal("1.00")
    assert scores[0].category_id == CATEGORY_IDS[0]
    assert scores[0].total_score == Decimal("0.7000")
    assert len(scores[0].aspect_scores) == 5
    assert sum(item.contribution for item in scores[0].aspect_scores) == Decimal(
        "0.7000"
    )


def test_category_scores_reject_incomplete_or_duplicate_aspect_matrix() -> None:
    values = _similarities()
    with pytest.raises(ValueError, match="complete five-aspect matrix"):
        calculate_category_scores(
            values[:-1],
            weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
            expected_category_count=7,
        )

    with pytest.raises(ValueError, match="duplicate"):
        calculate_category_scores(
            (*values, values[0]),
            weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
            expected_category_count=7,
        )


def test_scoring_route_honors_inclusive_score_and_margin_boundaries() -> None:
    low_scores = calculate_category_scores(
        _similarities(
            top_score=Decimal("0.599999"),
            second_score=Decimal("0.40"),
        ),
        weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
        expected_category_count=7,
    )
    assert decide_scoring_route(
        low_scores,
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
    ).route is CategoryScoringRoute.HUMAN_REVIEW_LOW_SCORE

    exact_margin_scores = calculate_category_scores(
        _similarities(
            top_score=Decimal("0.65"),
            second_score=Decimal("0.60"),
        ),
        weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
        expected_category_count=7,
    )
    exact_margin = decide_scoring_route(
        exact_margin_scores,
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
    )
    assert exact_margin.score_gap == Decimal("0.0500")
    assert exact_margin.route is CategoryScoringRoute.BOUNDARY_DISAMBIGUATION

    direct_scores = calculate_category_scores(
        _similarities(
            top_score=Decimal("0.6501"),
            second_score=Decimal("0.60"),
        ),
        weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
        expected_category_count=7,
    )
    assert decide_scoring_route(
        direct_scores,
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
    ).route is CategoryScoringRoute.DIRECT_TOP1


def test_equal_scores_have_deterministic_order_and_require_disambiguation() -> None:
    scores = calculate_category_scores(
        _similarities(
            top_score=Decimal("0.70"),
            second_score=Decimal("0.70"),
        ),
        weights=DEFAULT_CATEGORY_SCORE_WEIGHTS,
        expected_category_count=7,
    )

    assert scores[0].category_id.int < scores[1].category_id.int
    decision = decide_scoring_route(
        scores,
        score_threshold=Decimal("0.60"),
        ambiguity_margin=Decimal("0.05"),
    )
    assert decision.score_gap == Decimal("0.0000")
    assert decision.route is CategoryScoringRoute.BOUNDARY_DISAMBIGUATION
