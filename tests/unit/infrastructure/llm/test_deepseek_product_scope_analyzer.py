from __future__ import annotations

import json
from collections.abc import Callable
from http import HTTPStatus

import httpx
import pytest
from pydantic import SecretStr

from app.domain.product_document_scope import ProductScopeDecision
from app.agents.product_scope_output_schemas import EvidenceCandidate
from app.domain.document_ir import DocumentBlockType
from app.infrastructure.llm.deepseek_product_scope_analyzer import (
    DeepSeekProductScopeAnalyzer,
)


def _title_response(
    content: object,
    *,
    finish_reason: str = "stop",
) -> httpx.Response:
    """构造与 DeepSeek Chat Completions 契约一致的测试响应。"""
    return httpx.Response(
        HTTPStatus.OK,
        json={
            "choices": [
                {
                    "finish_reason": finish_reason,
                    "message": {"content": content},
                }
            ]
        },
    )


def _valid_title_response() -> httpx.Response:
    """返回一个通过产品范围输出模型校验的响应。"""
    return _title_response(
        json.dumps(
            {
                "decision": "SINGLE",
                "products": [{"name": "electrocardiograph", "model": "ECG-1000"}],
                "evidence_block_ids": ["document-title"],
                "reason": "The title contains one concrete product model.",
            }
        )
    )


@pytest.mark.asyncio
async def test_title_analysis_uses_json_output_and_validates_response() -> None:
    captured_request: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured_request.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "decision": "SINGLE",
                                    "products": [
                                        {"name": "心电图机", "model": "ECG-1000"}
                                    ],
                                    "evidence_block_ids": ["document-title"],
                                    "reason": "文件名只有一个型号",
                                },
                                ensure_ascii=False,
                            )
                        },
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        output = await analyzer.judge_document_title("ECG-1000产品说明书")

    assert output.decision is ProductScopeDecision.SINGLE
    assert captured_request["model"] == "deepseek-v4-flash"
    assert captured_request["response_format"] == {"type": "json_object"}
    assert captured_request["thinking"] == {"type": "disabled"}
    assert "json" in str(captured_request["messages"]).lower()


@pytest.mark.asyncio
async def test_empty_json_output_is_rejected_without_becoming_unknown() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": ""}}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="empty"):
            await analyzer.judge_document_title("unknown")


@pytest.mark.asyncio
async def test_long_evidence_is_chunked_and_distinct_single_models_merge_to_multiple() -> None:
    call_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        model = "ECG-A" if call_count == 1 else "ECG-B"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "decision": "SINGLE",
                                    "products": [{"model": model}],
                                    "evidence_block_ids": ["body-1"],
                                    "reason": "当前分片出现一个型号",
                                }
                            )
                        },
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
            max_input_characters=10,
            chunk_overlap_characters=0,
        )
        output = await analyzer.extract_product_identities(
            heading="型号",
            content="A" * 10 + "B" * 10,
            block_ids=("title-1", "body-1"),
        )

    assert call_count == 2
    assert output.decision is ProductScopeDecision.MULTIPLE
    assert [product.model for product in output.products] == ["ECG-A", "ECG-B"]


@pytest.mark.asyncio
async def test_candidate_lists_are_batched_without_allowing_cross_batch_ids() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        payload = json.loads(request.content)
        user_content = payload["messages"][1]["content"]
        selected_id = "title-1" if "title-1" in user_content else "title-2"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps(
                                {
                                    "selected": [
                                        {
                                            "block_id": selected_id,
                                            "block_type": "TITLE",
                                        }
                                    ],
                                    "reason": "候选可能包含型号",
                                }
                            )
                        },
                    }
                ]
            },
        )

    candidates = [
        EvidenceCandidate(
            block_id=f"title-{index}",
            block_type=DocumentBlockType.TITLE,
            text="X" * 50,
            physical_page_number=index,
            level=1,
        )
        for index in (1, 2)
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
            max_input_characters=100,
            chunk_overlap_characters=0,
        )
        output = await analyzer.select_evidence_candidates(candidates)

    assert request_count == 2
    assert [selected.block_id for selected in output.selected] == [
        "title-1",
        "title-2",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_response_factory",
    [
        lambda: httpx.Response(
            HTTPStatus.OK,
            content=b"not-json",
            headers={"Content-Type": "application/json"},
        ),
        lambda: httpx.Response(HTTPStatus.OK, json={"choices": []}),
        lambda: _title_response(
            _valid_title_response().json()["choices"][0]["message"]["content"],
            finish_reason="length",
        ),
        lambda: _title_response(""),
        lambda: _title_response("```json\n{}\n```"),
        lambda: _title_response(
            json.dumps(
                {
                    "decision": "SINGLE",
                    "products": [],
                    "evidence_block_ids": [],
                    "reason": "The output violates the SINGLE cardinality contract.",
                }
            )
        ),
    ],
    ids=[
        "invalid-http-json",
        "invalid-response-contract",
        "truncated-content",
        "empty-content",
        "invalid-content-json",
        "invalid-output-schema",
    ],
)
async def test_response_content_error_is_retried_and_can_recover(
    invalid_response_factory: Callable[[], httpx.Response],
) -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            return invalid_response_factory()
        return _valid_title_response()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        output = await analyzer.judge_document_title("ECG-1000")

    assert request_count == 2
    assert output.decision is ProductScopeDecision.SINGLE


@pytest.mark.asyncio
async def test_persistent_invalid_json_stops_at_the_configured_attempt_limit() -> None:
    request_count = 0
    max_retries = 2

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _title_response("not-json")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=max_retries,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="invalid JSON"):
            await analyzer.judge_document_title("ECG-1000")

    assert request_count == max_retries + 1


@pytest.mark.asyncio
async def test_transport_and_content_failures_share_one_attempt_limit() -> None:
    request_count = 0
    max_retries = 2

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            raise httpx.ConnectError("temporary connection failure", request=request)
        if request_count == 2:
            return _title_response("not-json")
        return _valid_title_response()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=max_retries,
            retry_backoff_seconds=0,
        )
        output = await analyzer.judge_document_title("ECG-1000")

    assert request_count == max_retries + 1
    assert output.decision is ProductScopeDecision.SINGLE


@pytest.mark.asyncio
async def test_retryable_http_status_can_recover() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            return httpx.Response(HTTPStatus.SERVICE_UNAVAILABLE)
        return _valid_title_response()

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        output = await analyzer.judge_document_title("ECG-1000")

    assert request_count == 2
    assert output.decision is ProductScopeDecision.SINGLE


@pytest.mark.asyncio
async def test_non_retryable_http_status_fails_without_another_request() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(HTTPStatus.BAD_REQUEST)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        analyzer = DeepSeekProductScopeAnalyzer(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("test-secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(httpx.HTTPStatusError):
            await analyzer.judge_document_title("ECG-1000")

    assert request_count == 1
