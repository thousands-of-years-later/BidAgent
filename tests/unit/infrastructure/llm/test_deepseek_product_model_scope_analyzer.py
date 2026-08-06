from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.agents.product_model_scope_output_schemas import (
    BodyScopeInputBlock,
    HeadingScopeDecision,
)
from app.domain.document_ir import DocumentBlockType
from app.infrastructure.llm.deepseek_product_model_scope_analyzer import (
    DeepSeekProductModelScopeAnalyzer,
)


def _response(payload: dict[str, object]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": json.dumps(payload, ensure_ascii=False)},
                }
            ]
        },
    )


@pytest.mark.asyncio
async def test_heading_request_uses_json_output_and_validates_whitelist() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(
            {
                "decision": "EXPLICIT",
                "models": ["M1"],
                "evidence_block_id": "h1",
                "reason": "标题出现 M1",
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductModelScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        output = await analyzer.judge_heading_scope(
            block_id="h1",
            title="M1 专属功能",
            inherited_models=("M1", "M2"),
            all_models=("M1", "M2"),
        )

    assert output.decision is HeadingScopeDecision.EXPLICIT
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["thinking"] == {"type": "disabled"}
    assert "M2" in str(captured["messages"])


@pytest.mark.asyncio
async def test_heading_model_outside_whitelist_is_rejected() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response(
            {
                "decision": "EXPLICIT",
                "models": ["M3"],
                "evidence_block_id": "h1",
                "reason": "越界",
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductModelScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="whitelist"):
            await analyzer.judge_heading_scope(
                block_id="h1",
                title="M3",
                inherited_models=("M1", "M2"),
                all_models=("M1", "M2"),
            )


@pytest.mark.asyncio
async def test_body_rejects_invalid_evidence_and_need_more_when_forced_complete() -> None:
    responses = iter(
        [
            _response(
                {
                    "decision": "COMPLETE",
                    "fragments": [
                        {"category": "MODEL_FACT", "content": "M1事实", "models": ["M1"]}
                    ],
                    "evidence_block_ids": ["outside"],
                    "reason": "非法证据",
                }
            ),
            _response(
                {
                    "decision": "NEED_MORE",
                    "fragments": [],
                    "evidence_block_ids": ["t1"],
                    "reason": "需要下文",
                }
            ),
        ]
    )

    async def respond(request: httpx.Request) -> httpx.Response:
        return next(responses)

    block = BodyScopeInputBlock(
        block_id="t1",
        block_type=DocumentBlockType.TEXT,
        text="M1事实",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductModelScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="evidence"):
            await analyzer.classify_body_scope(
                heading="功能",
                inherited_models=("M1", "M2"),
                mentioned_models=("M1",),
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=True,
            )
        with pytest.raises(ValueError, match="must complete"):
            await analyzer.classify_body_scope(
                heading="功能",
                inherited_models=("M1", "M2"),
                mentioned_models=("M1",),
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=False,
            )


@pytest.mark.asyncio
async def test_oversized_body_prompt_fails_before_network_request() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _response({})

    block = BodyScopeInputBlock(
        block_id="t1",
        block_type=DocumentBlockType.TEXT,
        text="M1" + "A" * 200,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductModelScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
            max_input_characters=80,
        )
        with pytest.raises(ValueError, match="input limit"):
            await analyzer.classify_body_scope(
                heading=None,
                inherited_models=("M1", "M2"),
                mentioned_models=("M1",),
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=False,
            )

    assert request_count == 0
