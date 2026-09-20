from __future__ import annotations

import asyncio
import base64
import json
from http import HTTPStatus
from typing import TypeVar

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.agents.bid_table_vision_output_schemas import (
    VisionTableDeviceName,
    VisionTableDeviceNameOutput,
    VisionTableParameterDevice,
    VisionTableParameterOutput,
)
from app.application.ports.bid_table_vision import (
    TenderTableImageRenderer,
    VisualTableImage,
)
from app.business.bid_parsing.tender_device_library import TenderTableGroup
from app.domain.bid_device_library import normalize_device_name
from app.shared.constants import (
    DEFAULT_VISION_MAX_IMAGES_PER_REQUEST,
    DEFAULT_VISION_MAX_OUTPUT_TOKENS,
    DEFAULT_VISION_MAX_RETRIES,
    DEFAULT_VISION_RETRY_BACKOFF_SECONDS,
    DEFAULT_VISION_TIMEOUT_SECONDS,
)


OutputModel = TypeVar("OutputModel", bound=BaseModel)
VISION_RETRYABLE_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
VISION_RETRY_BACKOFF_BASE = 2
VISION_SYSTEM_PROMPT = (
    "你负责从给定的招标参数表图片中识别具体医疗设备名称及其所在逻辑行。"
    "只能返回图片中逐字可见的设备名；source_block_id 必须复制输入元数据；"
    "source_row_index 是该原表零基逻辑行号且不能是表头第0行。"
    "输出根对象必须严格为："
    '{"devices":[{"device_name":"图片中的原文设备名",'
    '"source_block_id":"输入块ID","source_row_index":1}]}。'
    '没有设备或无法确定时输出 {"devices":[]}；不得增加字段、解释或Markdown。'
)
VISION_PARAMETER_SYSTEM_PROMPT = (
    "你负责逐字读取招标表格图片中每台设备的参数。只返回图片中明确可见的事实；"
    "若输入提供已确定设备名，可将其作为归属上下文。每个事实必须给出原图元数据中的"
    "source_block_id、rendered_page_number，以及同时包含参数键和值或完整陈述的"
    "evidence_text。无法看清、归属不明确或缺少原文证据的事实不要输出。"
    "根对象严格为 {\"devices\":[{\"device_name\":\"原文设备名\",\"facts\":["
    "{\"kind\":\"KEY_VALUE\",\"key_text\":\"参数名\",\"value_text\":\"参数值\","
    "\"source_block_id\":\"输入块ID\",\"rendered_page_number\":1,"
    "\"evidence_text\":\"逐字可见的参数原文\"}]}]}；纯陈述使用 kind=STATEMENT、"
    "statement_text，省略 key_text/value_text。没有确定事实时返回 {\"devices\":[]}。"
    "不要输出解释或 Markdown。"
)


class OpenAICompatibleBidTableVision:
    """OpenAI Chat Completions 兼容的 PDF 表格设备名视觉适配器。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str,
        renderer: TenderTableImageRenderer,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = DEFAULT_VISION_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_VISION_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_VISION_RETRY_BACKOFF_SECONDS,
        max_output_tokens: int = DEFAULT_VISION_MAX_OUTPUT_TOKENS,
        max_images_per_request: int = DEFAULT_VISION_MAX_IMAGES_PER_REQUEST,
    ) -> None:
        if not base_url.strip() or not model.strip():
            raise ValueError("vision base URL and model must not be blank")
        if max_images_per_request <= 0:
            raise ValueError("vision image batch limit must be positive")
        self._endpoint = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._renderer = renderer
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_output_tokens = max_output_tokens
        self._max_images_per_request = max_images_per_request

    @property
    def model_name(self) -> str:
        return self._model

    async def identify_device_names(
        self,
        pdf_stream,
        table_group: TenderTableGroup,
    ) -> VisionTableDeviceNameOutput:
        images = await asyncio.to_thread(
            self._renderer.render,
            pdf_stream,
            table_group,
        )
        devices: list[VisionTableDeviceName] = []
        for start in range(0, len(images), self._max_images_per_request):
            batch = images[start : start + self._max_images_per_request]
            output = await self._request(batch, VisionTableDeviceNameOutput)
            self._validate_positions(output, batch)
            devices.extend(output.devices)
        return VisionTableDeviceNameOutput(devices=tuple(devices))

    async def extract_parameters(
        self,
        images: tuple[VisualTableImage, ...],
        *,
        known_device_name: str | None = None,
    ) -> VisionTableParameterOutput:
        """按图片批次提取事实，并核验每条事实确实引用了本批发送的图片。"""
        if not images:
            raise ValueError("visual parameter extraction requires table images")
        if known_device_name is not None and not known_device_name.strip():
            raise ValueError("known device name must not be blank")
        merged: dict[str, VisionTableParameterDevice] = {}
        for start in range(0, len(images), self._max_images_per_request):
            batch = images[start : start + self._max_images_per_request]
            output = await self._request_parameter_batch(batch, known_device_name)
            allowed = {
                (image.source_block_id, image.rendered_page_number)
                for image in batch
            }
            for device in output.devices:
                if known_device_name is not None and (
                    normalize_device_name(device.device_name)
                    != normalize_device_name(known_device_name)
                ):
                    raise ValueError("vision returned a device outside the known name")
                for fact in device.facts:
                    if (fact.source_block_id, fact.rendered_page_number) not in allowed:
                        raise ValueError("visual fact source is outside the image whitelist")
                key = normalize_device_name(device.device_name)
                previous = merged.get(key)
                merged[key] = (
                    device
                    if previous is None
                    else VisionTableParameterDevice(
                        device_name=previous.device_name,
                        facts=(*previous.facts, *device.facts),
                    )
                )
        return VisionTableParameterOutput(devices=tuple(merged.values()))

    async def _request_parameter_batch(
        self,
        images: tuple[VisualTableImage, ...],
        known_device_name: str | None,
    ) -> VisionTableParameterOutput:
        metadata = [
            {
                "source_block_id": image.source_block_id,
                "rendered_page_number": image.rendered_page_number,
                "original_page_number": image.original_page_number,
            }
            for image in images
        ]
        user_content: list[dict[str, object]] = [
            {
                "type": "text",
                "text": json.dumps(
                    {
                        "table_images": metadata,
                        "known_device_name": known_device_name,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
        ]
        user_content.extend(
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64,"
                    + base64.b64encode(image.png_bytes).decode("ascii")
                },
            }
            for image in images
        )
        payload: dict[str, object] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": VISION_PARAMETER_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": self._max_output_tokens,
        }
        response = await self._post_with_retry(payload)
        return self._parse(response, VisionTableParameterOutput)

    async def _request(self, images, output_type: type[OutputModel]) -> OutputModel:
        metadata = [
            {
                "source_block_id": image.source_block_id,
                "physical_page_number": image.physical_page_number,
                "source_row_count": image.source_row_count,
            }
            for image in images
        ]
        user_content: list[dict[str, object]] = [
            {
                "type": "text",
                "text": json.dumps(
                    {"table_images": metadata},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            }
        ]
        user_content.extend(
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64,"
                    + base64.b64encode(image.png_bytes).decode("ascii")
                },
            }
            for image in images
        )
        payload: dict[str, object] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": VISION_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": self._max_output_tokens,
        }
        response = await self._post_with_retry(payload)
        return self._parse(response, output_type)

    async def _post_with_retry(self, payload: dict[str, object]) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
            except httpx.TransportError as error:
                last_error = error
            else:
                if response.status_code not in VISION_RETRYABLE_STATUS_CODES:
                    response.raise_for_status()
                    return response
                last_error = httpx.HTTPStatusError(
                    "retryable vision response",
                    request=response.request,
                    response=response,
                )
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds
                    * (VISION_RETRY_BACKOFF_BASE**attempt)
                )
        if last_error is None:
            raise RuntimeError("vision request failed without an error")
        raise last_error

    @staticmethod
    def _validate_positions(output, images) -> None:
        allowed = {
            image.source_block_id: image.source_row_count for image in images
        }
        for device in output.devices:
            row_count = allowed.get(device.source_block_id)
            if row_count is None:
                raise ValueError("vision returned a source block outside the whitelist")
            if device.source_row_index >= row_count:
                raise ValueError("vision returned an out-of-range source row")

    @staticmethod
    def _parse(response: httpx.Response, output_type: type[OutputModel]) -> OutputModel:
        try:
            body = response.json()
            choice = body["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("vision JSON output was truncated")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("vision returned empty JSON content")
            return output_type.model_validate(json.loads(content))
        except (
            AttributeError,
            IndexError,
            KeyError,
            TypeError,
            json.JSONDecodeError,
            ValidationError,
        ) as error:
            raise ValueError("vision response contract is invalid") from error

    async def _post(self, payload: dict[str, object]) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        if self._client is not None:
            return await self._client.post(
                self._endpoint,
                headers=headers,
                json=payload,
                timeout=self._timeout,
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(self._endpoint, headers=headers, json=payload)
