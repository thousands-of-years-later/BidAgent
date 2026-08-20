from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.domain.product_profile import ProductSemanticCandidate
from app.infrastructure.llm.deepseek_product_category_disambiguator import (
    DeepSeekProductCategoryDisambiguator,
)


def _candidate(document_id: str) -> ProductSemanticCandidate:
    return ProductSemanticCandidate(
        document_id=document_id,
        sequence_no=1,
        semantic_text="设备支持十二导联短时采集并现场出具报告",
        source_hash="a" * 64,
        generation=2,
        bm25_score=1.1,
        vector_similarity=0.8,
    )


@pytest.mark.asyncio
async def test_disambiguator_sends_real_names_oriented_features_and_whitelist() -> None:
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
                            "content": (
                                '{"decision":"心电采集终端",'
                                '"evidence_document_ids":["doc-1"]}'
                            )
                        },
                    }
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = DeepSeekProductCategoryDisambiguator(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        output = await adapter.disambiguate(
            product_name="数字式心电图机",
            product_model="ECG-12",
            category_a_name="心电采集终端",
            category_a_features=("十二导联短时检查",),
            category_b_name="动态监测设备与系统",
            category_b_features=("数小时至数日连续监测",),
            candidates=(_candidate("doc-1"),),
        )

    assert output.decision == "心电采集终端"
    user_payload = json.loads(captured["messages"][1]["content"])
    assert user_payload["candidate_categories"][0]["boundary_features"] == [
        "十二导联短时检查"
    ]


@pytest.mark.asyncio
async def test_disambiguator_rejects_third_category_and_outside_evidence() -> None:
    responses = iter(
        (
            '{"decision":"远程医疗服务体系","evidence_document_ids":["doc-1"]}',
            '{"decision":"心电采集终端","evidence_document_ids":["invented"]}',
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": next(responses)},
                    }
                ]
            },
            request=request,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = DeepSeekProductCategoryDisambiguator(
            base_url="http://deepseek.test",
            api_key=SecretStr("secret"),
            model="deepseek-test",
            client=client,
            max_retries=0,
        )
        kwargs = {
            "product_name": "心电图机",
            "product_model": None,
            "category_a_name": "心电采集终端",
            "category_a_features": ("短时采集",),
            "category_b_name": "动态监测设备与系统",
            "category_b_features": ("长程监测",),
            "candidates": (_candidate("doc-1"),),
        }
        with pytest.raises(ValueError, match="candidate category"):
            await adapter.disambiguate(**kwargs)
        with pytest.raises(ValueError, match="whitelist"):
            await adapter.disambiguate(**kwargs)
