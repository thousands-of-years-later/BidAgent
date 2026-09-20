from __future__ import annotations

import json
from http import HTTPStatus

import httpx
import pytest
from pydantic import SecretStr

from app.application.ports.bid_table_vision import (
    RenderedTenderTableImage,
    VisualTableImage,
)
from app.business.bid_parsing.tender_device_library import (
    LocatedDocumentBlock,
    TenderTableFragment,
    TenderTableGroup,
    TenderTableGridParser,
)
from app.domain.document_ir import DocumentBlock, DocumentBlockSource, DocumentBlockType
from app.infrastructure.llm.openai_bid_table_vision import OpenAICompatibleBidTableVision


def _group() -> TenderTableGroup:
    block = DocumentBlock(
        id="table-1",
        type=DocumentBlockType.TABLE,
        text="设备 | 参数\n监护仪 | 1000Hz",
        bbox=(100.0, 100.0, 900.0, 900.0),
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/1",
            mineru_page_idx=0,
        ),
    )
    grid = TenderTableGridParser().parse(block)
    fragment = TenderTableFragment(
        located=LocatedDocumentBlock(order=0, physical_page_number=1, block=block),
        grid=grid,
    )
    return TenderTableGroup(
        group_id="table-group:table-1",
        fragments=(fragment,),
        grid=grid,
    )


class _Renderer:
    def render(self, stream, group):
        return (
            RenderedTenderTableImage(
                source_block_id="table-1",
                physical_page_number=1,
                source_row_count=2,
                png_bytes=b"png-bytes",
            ),
        )


class _ThreeImageRenderer:
    def render(self, stream, group):
        return tuple(
            RenderedTenderTableImage(
                source_block_id=f"table-{index}",
                physical_page_number=index,
                source_row_count=2,
                png_bytes=f"png-{index}".encode(),
            )
            for index in range(1, 4)
        )


def _response(payload: object) -> httpx.Response:
    return httpx.Response(
        HTTPStatus.OK,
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
async def test_vision_extracts_parameters_from_images_and_validates_source() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(
            {
                "devices": [
                    {
                        "device_name": "监护仪",
                        "facts": [
                            {
                                "kind": "KEY_VALUE",
                                "key_text": "心率",
                                "value_text": "30～300 次/分",
                                "source_block_id": "table-1",
                                "rendered_page_number": 1,
                                "evidence_text": "心率 30～300 次/分",
                            }
                        ],
                    }
                ]
            }
        )

    image = VisualTableImage(
        source_block_id="table-1",
        rendered_page_number=1,
        original_page_number=None,
        png_bytes=b"png-bytes",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=0,
        )
        output = await vision.extract_parameters((image,), known_device_name="监护仪")

    assert output.devices[0].facts[0].value_text == "30～300 次/分"
    assert "监护仪" in json.dumps(captured["messages"], ensure_ascii=False)
    assert "30～300" not in json.dumps(captured["messages"], ensure_ascii=False)


@pytest.mark.asyncio
async def test_vision_rejects_parameter_fact_from_another_image() -> None:
    async def respond(request: httpx.Request) -> httpx.Response:
        return _response(
            {
                "devices": [
                    {
                        "device_name": "监护仪",
                        "facts": [
                            {
                                "kind": "KEY_VALUE",
                                "key_text": "心率",
                                "value_text": "30～300",
                                "source_block_id": "other-table",
                                "rendered_page_number": 1,
                                "evidence_text": "心率 30～300",
                            }
                        ],
                    }
                ]
            }
        )

    image = VisualTableImage("table-1", 1, 1, b"png-bytes")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=0,
        )
        with pytest.raises(ValueError, match="whitelist"):
            await vision.extract_parameters((image,))


@pytest.mark.asyncio
async def test_vision_sends_only_image_metadata_and_returns_validated_positions() -> None:
    captured: dict[str, object] = {}

    async def respond(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return _response(
            {
                "devices": [
                    {
                        "device_name": "监护仪",
                        "source_block_id": "table-1",
                        "source_row_index": 1,
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=0,
        )
        output = await vision.identify_device_names(object(), _group())

    assert output.devices[0].device_name == "监护仪"
    assert captured["model"] == "vision-model"
    assert captured["response_format"] == {"type": "json_object"}
    messages = captured["messages"]
    assert isinstance(messages, list)
    user_content = messages[1]["content"]
    assert isinstance(user_content, list)
    assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "1000Hz" not in json.dumps(captured, ensure_ascii=False)


@pytest.mark.asyncio
async def test_vision_rejects_out_of_range_row_without_retry() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return _response(
            {
                "devices": [
                    {
                        "device_name": "监护仪",
                        "source_block_id": "table-1",
                        "source_row_index": 2,
                    }
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="row"):
            await vision.identify_device_names(object(), _group())

    assert request_count == 1


@pytest.mark.asyncio
async def test_vision_retries_retryable_status_and_accepts_empty_business_result() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        if request_count == 1:
            return httpx.Response(HTTPStatus.SERVICE_UNAVAILABLE)
        return _response({"devices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=1,
            retry_backoff_seconds=0,
        )
        output = await vision.identify_device_names(object(), _group())

    assert output.devices == ()
    assert request_count == 2


@pytest.mark.asyncio
async def test_vision_invalid_json_is_not_retried() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "not-json"},
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(ValueError, match="contract"):
            await vision.identify_device_names(object(), _group())

    assert request_count == 1


@pytest.mark.asyncio
async def test_vision_http_failure_does_not_expose_authorization_secret() -> None:
    authorization = ""

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal authorization
        authorization = request.headers["Authorization"]
        return httpx.Response(HTTPStatus.UNAUTHORIZED)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("vision-private-key"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(httpx.HTTPStatusError) as captured:
            await vision.identify_device_names(object(), _group())

    assert authorization == "Bearer vision-private-key"
    assert "vision-private-key" not in str(captured.value)
    assert "vision-private-key" not in repr(captured.value)


@pytest.mark.asyncio
async def test_vision_transport_timeout_exhausts_bounded_retries() -> None:
    request_count = 0

    async def respond(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        raise httpx.ReadTimeout("vision timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_Renderer(),
            client=client,
            max_retries=2,
            retry_backoff_seconds=0,
        )
        with pytest.raises(httpx.ReadTimeout):
            await vision.identify_device_names(object(), _group())

    assert request_count == 3


@pytest.mark.asyncio
async def test_vision_batches_complete_table_images_without_dropping_positions() -> None:
    batch_sizes: list[int] = []

    async def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        metadata = json.loads(payload["messages"][1]["content"][0]["text"])[
            "table_images"
        ]
        batch_sizes.append(len(metadata))
        return _response(
            {
                "devices": [
                    {
                        "device_name": f"设备-{item['source_block_id']}",
                        "source_block_id": item["source_block_id"],
                        "source_row_index": 1,
                    }
                    for item in metadata
                ]
            }
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        vision = OpenAICompatibleBidTableVision(
            base_url="https://vision.example/v1",
            api_key=SecretStr("secret"),
            model="vision-model",
            renderer=_ThreeImageRenderer(),
            client=client,
            max_retries=0,
            max_images_per_request=2,
        )
        output = await vision.identify_device_names(object(), _group())

    assert batch_sizes == [2, 1]
    assert tuple(item.source_block_id for item in output.devices) == (
        "table-1",
        "table-2",
        "table-3",
    )
