from __future__ import annotations

import json
from http import HTTPStatus

import httpx
import pytest
from pydantic import SecretStr

from app.agents.bid_document_section_prompts import (
    build_bid_document_section_user_prompt,
)
from app.domain.bid_document_section import TenderTopLevelSection
from app.infrastructure.llm.deepseek_bid_document_section_selector import (
    DeepSeekBidDocumentSectionSelector,
    TenderSectionPromptTooLargeError,
)


SECTIONS = (
    TenderTopLevelSection(
        identifier="第一章",
        title="投标邀请",
        source_block_id="index-1",
    ),
    TenderTopLevelSection(
        identifier="第二章",
        title="投标人须知",
        source_block_id="index-1",
    ),
    TenderTopLevelSection(
        identifier="第三章",
        title="招标内容与技术要求",
        source_block_id="index-1",
    ),
)


def _response(section_identifier: object, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        HTTPStatus.OK,
        json={
            "choices": [
                {
                    "finish_reason": finish_reason,
                    "message": {
                        "content": json.dumps(
                            {"section_identifier": section_identifier},
                            ensure_ascii=False,
                        )
                    },
                }
            ]
        },
    )


@pytest.mark.asyncio
async def test_selects_whitelisted_identifier_with_strict_json_output() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response("第三章")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        selector = DeepSeekBidDocumentSectionSelector(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        output = await selector.select_section(SECTIONS)

    assert output.section_identifier == "第三章"
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["thinking"] == {"type": "disabled"}
    assert captured["messages"][1]["content"] == build_bid_document_section_user_prompt(
        SECTIONS
    )
    assert "test-secret" not in json.dumps(captured, ensure_ascii=False)


@pytest.mark.asyncio
async def test_accepts_unknown_without_guessing() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response("UNKNOWN")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        selector = DeepSeekBidDocumentSectionSelector(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await selector.select_section(SECTIONS)

    assert output.section_identifier == "UNKNOWN"


@pytest.mark.asyncio
async def test_rejects_identifier_outside_input_whitelist() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response("第四章")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        selector = DeepSeekBidDocumentSectionSelector(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="whitelist"):
            await selector.select_section(SECTIONS)


@pytest.mark.asyncio
async def test_invalid_json_is_retried_within_one_attempt_budget() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": "not-json"}}
                    ]
                },
            )
        return _response("第三章")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        selector = DeepSeekBidDocumentSectionSelector(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        output = await selector.select_section(SECTIONS)

    assert request_count == 2
    assert output.section_identifier == "第三章"


@pytest.mark.asyncio
async def test_non_retryable_http_status_fails_immediately() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(HTTPStatus.BAD_REQUEST)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        selector = DeepSeekBidDocumentSectionSelector(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await selector.select_section(SECTIONS)

    assert request_count == 1


@pytest.mark.asyncio
async def test_prompt_over_limit_fails_before_network_call() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        raise AssertionError("oversized prompt must not reach the network")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        selector = DeepSeekBidDocumentSectionSelector(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
            max_input_characters=20,
        )
        with pytest.raises(TenderSectionPromptTooLargeError):
            await selector.select_section(SECTIONS)

