from __future__ import annotations

import json
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from app.application.evaluate_bid_device_product_compliance import ComplianceAgentContext
from app.domain.bid_device_product_compliance import (
    ComplianceAgentAction,
    ComplianceDecision,
    ComplianceRequirement,
)
from app.infrastructure.llm.deepseek_bid_device_product_compliance_agent import (
    DeepSeekBidDeviceProductComplianceAgent,
)


@pytest.mark.asyncio
async def test_agent_returns_strict_next_action_and_disables_thinking() -> None:
    captured = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "action": "FINISH",
                                    "decision": "UNKNOWN",
                                    "reason_code": "NO_EXPLICIT_EVIDENCE",
                                    "rationale": "现有产品证据无法支持明确结论",
                                },
                                ensure_ascii=False,
                            )
                        },
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        agent = DeepSeekBidDeviceProductComplianceAgent(
            base_url="https://llm.example.test/v1",
            api_key=SecretStr("secret"),
            model="test-model",
            client=client,
            retry_backoff_seconds=0,
        )
        turn = await agent.next_action(
            ComplianceAgentContext(
                product_id=UUID("00000000-0000-0000-0000-000000000001"),
                product_name="产品 A",
                requirement=ComplianceRequirement(
                    fact_id=UUID("00000000-0000-0000-0000-000000000002"),
                    text="支持远程控制",
                ),
                available_evidence=(),
                observations=(),
                step_number=1,
                remaining_searches=2,
            )
        )

    assert turn.action is ComplianceAgentAction.FINISH
    assert turn.decision is ComplianceDecision.UNKNOWN
    assert captured["thinking"] == {"type": "disabled"}
    assert captured["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_agent_rejects_oversized_context_without_network_call() -> None:
    calls = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        agent = DeepSeekBidDeviceProductComplianceAgent(
            base_url="https://llm.example.test/v1",
            api_key=SecretStr("secret"),
            model="test-model",
            client=client,
            max_input_characters=10,
        )
        with pytest.raises(ValueError, match="configured limit"):
            await agent.next_action(
                ComplianceAgentContext(
                    product_id=UUID("00000000-0000-0000-0000-000000000001"),
                    product_name="很长的产品名称",
                    requirement=ComplianceRequirement(
                        fact_id=UUID("00000000-0000-0000-0000-000000000002"),
                        text="很长的设备参数要求",
                    ),
                    available_evidence=(),
                    observations=(),
                    step_number=1,
                    remaining_searches=2,
                )
            )

    assert calls == 0
