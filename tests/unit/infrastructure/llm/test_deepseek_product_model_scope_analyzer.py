from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.agents.product_model_scope_output_schemas import BodyScopeInputBlock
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
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=True,
            )
        with pytest.raises(ValueError, match="must complete"):
            await analyzer.classify_body_scope(
                heading="功能",
                inherited_models=("M1", "M2"),
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=False,
            )


@pytest.mark.asyncio
async def test_body_llm_extracted_model_outside_whitelist_is_rejected() -> None:
    """LLM 自行从正文提取型号，白名单外输出必须被拒绝。"""
    captured_user_prompt: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured_user_prompt.update(json.loads(request.content))
        return _response(
            {
                "decision": "COMPLETE",
                "fragments": [
                    {
                        "category": "MODEL_FACT",
                        "content": "M3专属事实",
                        "models": ["M3"],
                    }
                ],
                "evidence_block_ids": ["t1"],
                "reason": "白名单外",
            }
        )

    block = BodyScopeInputBlock(
        block_id="t1",
        block_type=DocumentBlockType.TEXT,
        text="M3事实",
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
            await analyzer.classify_body_scope(
                heading="功能",
                inherited_models=("M1", "M2"),
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=False,
            )

    # 用户 prompt 必须携带白名单且不再携带 mentioned_models。
    user_prompt = str(captured_user_prompt["messages"][1]["content"])
    assert "all_models" in user_prompt
    assert "mentioned_models" not in user_prompt


@pytest.mark.asyncio
async def test_body_llm_extracts_model_without_mentioned_hint() -> None:
    """正文文本未逐字出现白名单型号时，LLM 自行提取的合法型号应被接受。"""
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response(
            {
                "decision": "COMPLETE",
                "fragments": [
                    {
                        "category": "MODEL_FACT",
                        "content": "该设备支持自动分析。",
                        "models": ["M1"],
                    }
                ],
                "evidence_block_ids": ["t1"],
                "reason": "正文提到 M1 功能",
            }
        )

    block = BodyScopeInputBlock(
        block_id="t1",
        block_type=DocumentBlockType.TEXT,
        text="该设备支持自动分析。",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductModelScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        output = await analyzer.classify_body_scope(
            heading="M1 专属功能",
            inherited_models=("M1", "M2"),
            all_models=("M1", "M2"),
            blocks=(block,),
            allow_need_more=False,
        )

    assert output.fragments[0].models == ("M1",)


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
                all_models=("M1", "M2"),
                blocks=(block,),
                allow_need_more=False,
            )

    assert request_count == 0
