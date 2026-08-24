from __future__ import annotations

import json
from http import HTTPStatus

import httpx
import pytest
from pydantic import SecretStr

from app.business.bid_parsing.tender_device_library import (
    CandidateReason,
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
)
from app.application.ports.bid_device_library_llm import BidDevicePromptSource
from app.domain.bid_device_library import TenderSourceReference
from app.infrastructure.llm.deepseek_bid_device_library import (
    DeepSeekBidDeviceLibraryLLM,
)


LINE = TenderCandidateLine(
    line_id="b1:0",
    text="设备名称：监护仪",
    reasons=(CandidateReason.TITLE,),
    order=0,
    source_ref=TenderSourceReference(block_id="b1", source_pointer="/1", line_index=0),
)
FACT_SOURCE_TEXT = "检测项目包括凝血酶原时间"
FACT_SOURCE = BidDevicePromptSource(
    source_id="docx-b1:1",
    text=FACT_SOURCE_TEXT,
    source_ref=TenderSourceReference(
        block_id="docx-b1",
        source_pointer="/1",
        line_index=1,
    ),
)
TABLE_HEADER_CELL = TenderTableCell(
    cell_id="table-1:r0c0",
    row=0,
    column=0,
    text="参数",
    source_ref=TenderSourceReference(
        block_id="table-1",
        source_pointer="/word/document.xml/table[1]",
    ),
    origin_cell_id="table-1:r0c0",
)
TABLE_CELL = TenderTableCell(
    cell_id="table-1:r1c0",
    row=1,
    column=0,
    text="采样率：1000Hz",
    source_ref=TenderSourceReference(
        block_id="table-1",
        source_pointer="/word/document.xml/table[1]",
    ),
    origin_cell_id="table-1:r1c0",
)
TABLE_GRID = TenderTableGrid(
    block_id="table-1",
    rows=((TABLE_HEADER_CELL,), (TABLE_CELL,)),
)
KEY_VALUE_SOURCE_TEXT = "独立的灌流系统≥ 2套"
KEY_VALUE_SOURCE = BidDevicePromptSource(
    source_id="docx-b000134:table",
    text=KEY_VALUE_SOURCE_TEXT,
    source_ref=TenderSourceReference(
        block_id="docx-b000134",
        source_pointer="/word/document.xml/table[1]",
    ),
)


def _response(payload: object, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        HTTPStatus.OK,
        json={
            "choices": [
                {
                    "finish_reason": finish_reason,
                    "message": {"content": json.dumps(payload, ensure_ascii=False)},
                }
            ]
        },
    )


@pytest.mark.asyncio
async def test_identify_device_lines_uses_json_and_validates_source_text() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response({"lines": [{"line_id": "b1:0", "device_names": ["监护仪"]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        output = await llm.identify_device_lines((LINE,))

    assert output.lines[0].device_names == ("监护仪",)
    assert captured["response_format"] == {"type": "json_object"}
    assert captured["thinking"] == {"type": "disabled"}


@pytest.mark.asyncio
async def test_identify_device_parameter_titles_uses_dedicated_title_contract() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(
            {"lines": [{"line_id": "b1:0", "device_names": ["监护仪"]}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="deepseek-v4-flash",
            client=client,
            max_retries=0,
        )
        output = await llm.identify_device_parameter_titles((LINE,))

    assert output.lines[0].device_names == ("监护仪",)
    messages = captured["messages"]
    assert isinstance(messages, list)
    assert "设备参数文件" in messages[0]["content"]
    user_payload = json.loads(messages[1]["content"])
    assert user_payload["titles"][0]["title_id"] == LINE.line_id


@pytest.mark.asyncio
async def test_identify_rejects_missing_line_and_hallucinated_name() -> None:
    responses = iter(
        [
            _response({"lines": []}),
            _response({"lines": [{"line_id": "b1:0", "device_names": ["呼吸机"]}]}),
        ]
    )

    async def respond(request: httpx.Request) -> httpx.Response:
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="exactly once"):
            await llm.identify_device_lines((LINE,))
        with pytest.raises(ValueError, match="source line"):
            await llm.identify_device_lines((LINE,))


@pytest.mark.asyncio
async def test_truncated_json_is_rejected() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response({"lines": []}, finish_reason="length")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="truncated"):
            await llm.identify_device_lines((LINE,))


@pytest.mark.asyncio
async def test_invalid_contract_is_not_retried() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": "{"}}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="contract"):
            await llm.identify_device_lines((LINE,))

    assert request_count == 1


@pytest.mark.asyncio
async def test_keyword_cell_request_sends_only_selected_cell_and_validates_exact_name() -> None:
    selected = TenderTableCell(
        cell_id="table-1:r2c0",
        row=2,
        column=0,
        text="设备名称：监护仪",
        source_ref=TenderSourceReference(
            block_id="table-1",
            source_pointer="/table-1",
            table_row=2,
            table_column=0,
        ),
        origin_cell_id="table-1:r2c0",
    )
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(
            {
                "cells": [
                    {
                        "cell_id": selected.cell_id,
                        "device_names": ["监护仪"],
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await llm.identify_table_device_name_cells((selected,))

    assert output.cells[0].device_names == ("监护仪",)
    messages = captured["messages"]
    assert isinstance(messages, list)
    user_payload = json.loads(messages[1]["content"])
    assert user_payload["evidence_cells"] == [
        {"cell_id": selected.cell_id, "text": selected.text}
    ]
    assert "table_markdown" not in user_payload


@pytest.mark.asyncio
async def test_segment_statement_accepts_an_exact_source_substring() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response(
            {
                "facts": [
                    {
                        "kind": "STATEMENT",
                        "key_text": None,
                        "value_text": None,
                        "statement_text": "包括凝血酶原时间",
                        "source_ids": [FACT_SOURCE.source_id],
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await llm.extract_segment_facts("全自动凝血分析流水线", (FACT_SOURCE,))

    assert output.facts[0].statement_text == "包括凝血酶原时间"


@pytest.mark.asyncio
async def test_segment_statement_rejects_llm_added_punctuation_without_retry() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _response(
            {
                "facts": [
                    {
                        "kind": "STATEMENT",
                        "key_text": None,
                        "value_text": None,
                        "statement_text": f"{FACT_SOURCE_TEXT}。",
                        "source_ids": [FACT_SOURCE.source_id],
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="statement must occur"):
            await llm.extract_segment_facts(
                "全自动凝血分析流水线",
                (FACT_SOURCE,),
            )

    assert request_count == 1


@pytest.mark.asyncio
async def test_segment_request_separates_control_metadata_from_evidence() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response({"facts": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await llm.extract_segment_facts(
            "全自动凝血分析流水线",
            (FACT_SOURCE,),
        )

    messages = captured["messages"]
    assert isinstance(messages, list)
    user_content = messages[1]["content"]
    assert isinstance(user_content, str)
    assert json.loads(user_content) == {
        "control": {"target_device_name": "全自动凝血分析流水线"},
        "evidence_sources": [
            {"source_id": FACT_SOURCE.source_id, "text": FACT_SOURCE_TEXT}
        ],
    }
    assert output.facts == ()


@pytest.mark.asyncio
async def test_header_request_uses_markdown_without_evidence_cells() -> None:
    """表头适配器只请求三态判断，不发送或接收来源证据字段。"""
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response({"verdict": "CONTAINS_PARAMETERS"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await llm.classify_table_header(TABLE_GRID)

    messages = captured["messages"]
    assert isinstance(messages, list)
    user_content = messages[1]["content"]
    assert isinstance(user_content, str)
    assert json.loads(user_content) == {
        "control": {"operation": "assess_parameter_header"},
        "table_markdown": "| 参数 |\n| --- |",
    }
    assert output.verdict.value == "CONTAINS_PARAMETERS"


@pytest.mark.asyncio
async def test_table_fact_request_uses_markdown_and_evidence_cells() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response({"facts": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await llm.extract_table_facts("监护仪", TABLE_GRID)

    messages = captured["messages"]
    assert isinstance(messages, list)
    user_content = messages[1]["content"]
    assert isinstance(user_content, str)
    payload = json.loads(user_content)
    assert payload["control"] == {
        "operation": "extract_device_facts",
        "target_device_name": "监护仪",
        "target_binding_confirmed": True,
    }
    assert payload["table_markdown"].startswith("| 参数 |")
    assert payload["evidence_cells"][1]["cell_id"] == TABLE_CELL.cell_id
    assert output.facts == ()


@pytest.mark.asyncio
async def test_segment_key_value_accepts_distinct_exact_source_fragments() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response(
            {
                "facts": [
                    {
                        "kind": "KEY_VALUE",
                        "key_text": "独立的灌流系统",
                        "value_text": "≥ 2套",
                        "statement_text": None,
                        "source_ids": [KEY_VALUE_SOURCE.source_id],
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        output = await llm.extract_segment_facts(
            "消化内镜洗消机",
            (KEY_VALUE_SOURCE,),
        )

    assert output.facts[0].key_text == "独立的灌流系统"
    assert output.facts[0].value_text == "≥ 2套"


@pytest.mark.asyncio
async def test_segment_key_value_rejects_duplicated_statement_without_retry() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _response(
            {
                "facts": [
                    {
                        "kind": "KEY_VALUE",
                        "key_text": KEY_VALUE_SOURCE_TEXT,
                        "value_text": KEY_VALUE_SOURCE_TEXT,
                        "statement_text": None,
                        "source_ids": [KEY_VALUE_SOURCE.source_id],
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="contract"):
            await llm.extract_segment_facts(
                "消化内镜洗消机",
                (KEY_VALUE_SOURCE,),
            )

    assert request_count == 1


@pytest.mark.asyncio
async def test_table_name_and_fact_requests_use_markdown_and_validate_rows() -> None:
    captured: list[dict[str, object]] = []
    responses = iter(
        [
            _response(
                {
                    "devices": [
                        {
                            "device_name": "采样率：1000Hz",
                            "row_index": 1,
                            "source_cell_ids": [TABLE_CELL.cell_id],
                        }
                    ]
                }
            ),
            _response({"facts": []}),
        ]
    )

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        names = await llm.identify_table_device_names(TABLE_GRID)
        facts = await llm.extract_table_facts("采样率：1000Hz", TABLE_GRID)

    assert names.devices[0].row_index == 1
    assert facts.facts == ()
    for request_payload in captured:
        messages = request_payload["messages"]
        assert isinstance(messages, list)
        user_payload = json.loads(messages[1]["content"])
        assert user_payload["table_markdown"].startswith("| 参数 |")
        assert user_payload["evidence_cells"][1]["cell_id"] == TABLE_CELL.cell_id


@pytest.mark.asyncio
async def test_cross_reference_rejects_cells_outside_second_logical_row_before_request() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _response({"verdict": "NO_REFERENCE"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="second logical row"):
            await llm.detect_cross_reference((TABLE_HEADER_CELL,))

    assert request_count == 0


@pytest.mark.asyncio
async def test_cross_reference_rejects_unknown_verdict_without_retry() -> None:
    """二态契约下，模型返回 UNKNOWN 是不可重试的响应契约错误。"""
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _response({"verdict": "UNKNOWN"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        llm = DeepSeekBidDeviceLibraryLLM(
            base_url="https://api.deepseek.com",
            api_key=SecretStr("secret"),
            model="model",
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="contract"):
            await llm.detect_cross_reference((TABLE_CELL,))

    assert request_count == 1
