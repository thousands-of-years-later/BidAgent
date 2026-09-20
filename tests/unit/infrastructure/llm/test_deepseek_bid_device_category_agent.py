from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryCandidate,
    BidDeviceCategoryScore,
    BidDeviceCategoryScoringDecision,
    BidDeviceCategoryScoringRoute,
    BidDeviceCategoryWeightedAspectScore,
    BidDeviceSemanticFeature,
)
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    TenderDeviceFact,
    TenderSourceReference,
)
from app.domain.category_profile import CategorySemanticAspect
from app.infrastructure.llm.deepseek_bid_device_category_agent import (
    DeepSeekBidDeviceCategoryAgent,
)


FACT_ID = UUID("00000000-0000-0000-0000-000000000011")
CATEGORY_A_ID = UUID("00000000-0000-0000-0000-000000000021")
CATEGORY_B_ID = UUID("00000000-0000-0000-0000-000000000022")


def _fact() -> TenderDeviceFact:
    return TenderDeviceFact(
        id=FACT_ID,
        device_id=UUID(int=10),
        sequence_no=1,
        kind=BidDeviceFactKind.KEY_VALUE,
        key_text="功能",
        value_text="支持十二导联同步采集",
        fact_status=BidDeviceFactStatus.CONFIRMED,
        extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
        source_refs=(
            TenderSourceReference(block_id="b1", source_pointer="/blocks/0"),
        ),
    )


def _category(category_id: UUID, name: str) -> BidDeviceCategoryCandidate:
    return BidDeviceCategoryCandidate(
        category_id=category_id,
        category_name=name,
        semantics={aspect: f"{name}-{aspect.value}" for aspect in CategorySemanticAspect},
    )


def _score(category_id: UUID, name: str, total: str) -> BidDeviceCategoryScore:
    return BidDeviceCategoryScore(
        category_id=category_id,
        category_name=name,
        aspect_scores=(
            BidDeviceCategoryWeightedAspectScore(
                aspect=CategorySemanticAspect.功能,
                cosine_similarity=Decimal(total),
                original_weight=Decimal("0.30"),
                normalized_weight=Decimal("1"),
                contribution=Decimal(total),
            ),
        ),
        total_score=Decimal(total),
    )


@pytest.mark.asyncio
async def test_mapper_sends_fact_whitelist_and_returns_sparse_mapping() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "features": [
                                        {
                                            "aspect": "功能",
                                            "fact_ids": [str(FACT_ID)],
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        },
                    }
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = DeepSeekBidDeviceCategoryAgent(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        output = await adapter.map_features(
            device_name="测试设备",
            facts=(_fact(),),
        )

    assert output.features[0].fact_ids == (FACT_ID,)
    user_payload = json.loads(captured["messages"][1]["content"])
    assert user_payload["facts"] == [
        {"fact_id": str(FACT_ID), "content": "功能：支持十二导联同步采集"}
    ]


@pytest.mark.asyncio
async def test_mapper_rejects_an_invented_fact_id() -> None:
    invented_id = UUID(int=999)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "features": [
                                        {
                                            "aspect": "功能",
                                            "fact_ids": [str(invented_id)],
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
                        },
                    }
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = DeepSeekBidDeviceCategoryAgent(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="whitelist"):
            await adapter.map_features(device_name="测试设备", facts=(_fact(),))


@pytest.mark.asyncio
async def test_disambiguator_accepts_only_top_two_and_fact_evidence() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "decision": "CATEGORY",
                                    "category_id": str(CATEGORY_A_ID),
                                    "evidence_fact_ids": [str(FACT_ID)],
                                    "matched_aspects": ["功能"],
                                    "review_reason": None,
                                },
                                ensure_ascii=False,
                            )
                        },
                    }
                ]
            },
            request=request,
        )

    category_a = _category(CATEGORY_A_ID, "心电采集终端")
    category_b = _category(CATEGORY_B_ID, "动态监测设备与系统")
    feature = BidDeviceSemanticFeature(
        aspect=CategorySemanticAspect.功能,
        fact_ids=(FACT_ID,),
        source_text="功能：支持十二导联同步采集",
    )
    scoring = BidDeviceCategoryScoringDecision(
        route=BidDeviceCategoryScoringRoute.LLM_DISAMBIGUATION,
        top1=_score(CATEGORY_A_ID, category_a.category_name, "0.80"),
        top2=_score(CATEGORY_B_ID, category_b.category_name, "0.77"),
        score_gap=Decimal("0.03"),
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = DeepSeekBidDeviceCategoryAgent(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        output = await adapter.disambiguate(
            device_name="测试设备",
            semantic_features=(feature,),
            category_a=category_a,
            category_b=category_b,
            scoring=scoring,
        )

    assert output.category_id == CATEGORY_A_ID
    user_payload = json.loads(captured["messages"][1]["content"])
    assert len(user_payload["candidate_categories"]) == 2
    assert set(user_payload["candidate_categories"][0]["semantics"]) == {"功能"}

