from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from http import HTTPStatus
from typing import TypeVar

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.agents.bid_device_library_output_schemas import (
    DeviceLineIdentificationOutput,
    SegmentFactExtractionOutput,
    TableCrossReferenceOutput,
    TableDeviceNameExtractionOutput,
    TableHeaderAssessmentOutput,
    TableDeviceCellIdentificationOutput,
)
from app.agents.bid_device_library_prompts import (
    CROSS_REFERENCE_SYSTEM_PROMPT,
    FACT_SYSTEM_PROMPT,
    HEADER_SYSTEM_PROMPT,
    IDENTIFY_SYSTEM_PROMPT,
    TABLE_DEVICE_NAME_SYSTEM_PROMPT,
    TABLE_DEVICE_CELL_SYSTEM_PROMPT,
    TABLE_FACT_SYSTEM_PROMPT,
    DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT,
    build_cross_reference_prompt,
    build_fact_prompt,
    build_header_prompt,
    build_identify_prompt,
    build_table_device_name_prompt,
    build_table_device_cell_prompt,
    build_table_fact_prompt,
    build_device_parameter_title_prompt,
    serialized_prompt_character_count,
    table_prompt_cells,
)
from app.application.ports.bid_device_library_llm import (
    BidDeviceLLMOutputTruncatedError,
    BidDevicePromptSource,
)
from app.business.bid_parsing.tender_device_library import (
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
    TenderSourceFidelityError,
    TenderSourceFidelityValidator,
)
from app.shared.constants import (
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
    MAX_BID_DEVICE_SOURCE_FIDELITY_RETRIES,
)


OutputModel = TypeVar("OutputModel", bound=BaseModel)
RETRYABLE_STATUS_CODES = frozenset(
    {
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)
RETRY_BACKOFF_BASE = 2
# 交叉引用判定的业务输入固定为表头后的第一条数据，即零基第二逻辑行。
CROSS_REFERENCE_LOGICAL_ROW_INDEX = 1


class BidDevicePromptTooLargeError(ValueError):
    """单次完整 JSON Prompt 超出配置上限，禁止截断。"""


class DeepSeekBidDeviceLibraryLLM:
    """招标与设备参数设备库的 DeepSeek JSON Output 适配器。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_DEEPSEEK_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
        max_output_tokens: int = DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
        max_input_characters: int = DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    ) -> None:
        self._endpoint = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._max_output_tokens = max_output_tokens
        self._max_input_characters = max_input_characters

    @property
    def model_name(self) -> str:
        return self._model

    async def identify_device_lines(
        self, lines: tuple[TenderCandidateLine, ...]
    ) -> DeviceLineIdentificationOutput:
        if not lines:
            raise ValueError("candidate lines must not be empty")
        expected = {line.line_id: line for line in lines}

        def validate_source(output: DeviceLineIdentificationOutput) -> None:
            actual = [item.line_id for item in output.lines]
            if len(actual) != len(expected) or set(actual) != set(expected):
                raise ValueError("LLM must return every input line exactly once")
            for item in output.lines:
                source_text = expected[item.line_id].text
                if any(name not in source_text for name in item.device_names):
                    raise TenderSourceFidelityError(
                        "device name must occur in its source line"
                    )

        return await self._request_with_source_fidelity_validation(
            IDENTIFY_SYSTEM_PROMPT,
            build_identify_prompt(lines),
            DeviceLineIdentificationOutput,
            validate_source,
        )

    async def identify_device_parameter_titles(
        self,
        titles: tuple[TenderCandidateLine, ...],
    ) -> DeviceLineIdentificationOutput:
        if not titles:
            raise ValueError("device parameter titles must not be empty")
        expected = {title.line_id: title for title in titles}

        def validate_source(output: DeviceLineIdentificationOutput) -> None:
            actual = [item.line_id for item in output.lines]
            if len(actual) != len(expected) or set(actual) != set(expected):
                raise ValueError("LLM must return every input title exactly once")
            for item in output.lines:
                source_text = expected[item.line_id].text
                if any(name not in source_text for name in item.device_names):
                    raise TenderSourceFidelityError(
                        "device name must occur in its source title"
                    )

        return await self._request_with_source_fidelity_validation(
            DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT,
            build_device_parameter_title_prompt(titles),
            DeviceLineIdentificationOutput,
            validate_source,
        )

    async def extract_segment_facts(
        self,
        device_name: str,
        items: tuple[BidDevicePromptSource, ...],
    ) -> SegmentFactExtractionOutput:
        sources = {item.source_id: item.text for item in items}

        def validate_source(output: SegmentFactExtractionOutput) -> None:
            TenderSourceFidelityValidator.validate_facts(output.facts, sources)

        return await self._request_with_source_fidelity_validation(
            FACT_SYSTEM_PROMPT,
            build_fact_prompt(device_name, items),
            SegmentFactExtractionOutput,
            validate_source,
        )

    async def classify_table_header(
        self, grid: TenderTableGrid
    ) -> TableHeaderAssessmentOutput:
        # 表头模型只负责三态分类，不再承担证据列定位；因此请求和响应均不包含
        # cell_id，第二逻辑行的选择由确定性的应用编排统一完成。
        return await self._request(
            HEADER_SYSTEM_PROMPT,
            build_header_prompt(grid),
            TableHeaderAssessmentOutput,
        )

    async def detect_cross_reference(
        self, cells: tuple[TenderTableCell, ...]
    ) -> TableCrossReferenceOutput:
        if not cells:
            raise ValueError("cross-reference evidence cells must not be empty")
        if any(cell.row != CROSS_REFERENCE_LOGICAL_ROW_INDEX for cell in cells):
            # 编排层会按证据列取第二行；适配器仍独立复核，避免其他调用方绕过契约，
            # 也确保无效证据不会产生一次包含错误正文范围的远程请求。
            raise ValueError(
                "cross-reference evidence must come from the second logical row"
            )
        return await self._request(
            CROSS_REFERENCE_SYSTEM_PROMPT,
            build_cross_reference_prompt(cells),
            TableCrossReferenceOutput,
        )

    async def identify_table_device_names(
        self,
        grid: TenderTableGrid,
    ) -> TableDeviceNameExtractionOutput:
        # 来源白名单必须与 Prompt 中实际外发的去重投影完全一致；原始网格里被折叠的
        # 重复格虽然仍用于本地追溯，但其 ID 没有发送给模型，不能接受模型猜测引用。
        cells = table_prompt_cells(grid)
        source_texts = {cell_id: cell.text for cell_id, cell in cells.items()}

        def validate_source(output: TableDeviceNameExtractionOutput) -> None:
            for device in output.devices:
                TenderSourceFidelityValidator.validate_device_name(
                    device.device_name,
                    device.source_cell_ids,
                    source_texts,
                )
                if any(
                    cells[cell_id].row != device.row_index
                    for cell_id in device.source_cell_ids
                ):
                    raise TenderSourceFidelityError(
                        "device row index does not match its source cells"
                    )

        return await self._request_with_source_fidelity_validation(
            TABLE_DEVICE_NAME_SYSTEM_PROMPT,
            build_table_device_name_prompt(grid),
            TableDeviceNameExtractionOutput,
            validate_source,
        )

    async def identify_table_device_name_cells(
        self,
        cells: tuple[TenderTableCell, ...],
    ) -> TableDeviceCellIdentificationOutput:
        if not cells:
            raise ValueError("keyword device cells must not be empty")
        expected = {cell.cell_id: cell for cell in cells}

        def validate_source(output: TableDeviceCellIdentificationOutput) -> None:
            actual = [item.cell_id for item in output.cells]
            if len(actual) != len(expected) or set(actual) != set(expected):
                raise ValueError("LLM must return every input cell exactly once")
            for item in output.cells:
                source_text = expected[item.cell_id].text
                if any(name not in source_text for name in item.device_names):
                    raise TenderSourceFidelityError(
                        "device name must occur in its source cell"
                    )

        return await self._request_with_source_fidelity_validation(
            TABLE_DEVICE_CELL_SYSTEM_PROMPT,
            build_table_device_cell_prompt(cells),
            TableDeviceCellIdentificationOutput,
            validate_source,
        )

    async def extract_table_facts(
        self,
        device_name: str,
        grid: TenderTableGrid,
    ) -> SegmentFactExtractionOutput:
        sources = {
            cell_id: cell.text for cell_id, cell in table_prompt_cells(grid).items()
        }

        def validate_source(output: SegmentFactExtractionOutput) -> None:
            TenderSourceFidelityValidator.validate_facts(output.facts, sources)

        return await self._request_with_source_fidelity_validation(
            TABLE_FACT_SYSTEM_PROMPT,
            build_table_fact_prompt(device_name, grid),
            SegmentFactExtractionOutput,
            validate_source,
        )

    async def _request_with_source_fidelity_validation(
        self,
        system_prompt: str,
        user_prompt: str,
        output_type: type[OutputModel],
        validate_source: Callable[[OutputModel], None],
    ) -> OutputModel:
        """对来源白名单或逐字原文错误执行独立且有上限的重新请求。"""
        for attempt in range(MAX_BID_DEVICE_SOURCE_FIDELITY_RETRIES + 1):
            output = await self._request(system_prompt, user_prompt, output_type)
            try:
                validate_source(output)
            except TenderSourceFidelityError:
                if attempt >= MAX_BID_DEVICE_SOURCE_FIDELITY_RETRIES:
                    raise
                await asyncio.sleep(
                    self._retry_backoff_seconds * (RETRY_BACKOFF_BASE**attempt)
                )
            else:
                return output
        raise RuntimeError("source fidelity retry loop ended without a result")

    async def _request(
        self,
        system_prompt: str,
        user_prompt: str,
        output_type: type[OutputModel],
    ) -> OutputModel:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if (
            serialized_prompt_character_count(system_prompt, user_prompt)
            > self._max_input_characters
        ):
            raise BidDevicePromptTooLargeError("bid device prompt exceeds configured limit")
        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": self._max_output_tokens,
        }
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._post(payload)
            except httpx.TransportError as error:
                last_error = error
            else:
                if response.status_code not in RETRYABLE_STATUS_CODES:
                    response.raise_for_status()
                    # JSON、字段和基数契约错误立即抛出；来源忠实度由外层专用预算
                    # 重新请求，避免把所有 ValueError 都误判成可恢复语义错误。
                    return self._parse(response, output_type)
                last_error = httpx.HTTPStatusError(
                    "retryable DeepSeek response",
                    request=response.request,
                    response=response,
                )
            if attempt < self._max_retries:
                await asyncio.sleep(
                    self._retry_backoff_seconds * (RETRY_BACKOFF_BASE**attempt)
                )
        if last_error is None:
            raise RuntimeError("DeepSeek bid device request failed without an error")
        raise last_error

    @staticmethod
    def _parse(response: httpx.Response, output_type: type[OutputModel]) -> OutputModel:
        try:
            body = response.json()
            choice = body["choices"][0]
            if choice.get("finish_reason") == "length":
                # 只有服务端明确声明因长度停止时才暴露可细分异常。普通非法 JSON 仍是
                # 不可重试的契约错误，不能借细分批次掩盖模型响应格式问题。
                raise BidDeviceLLMOutputTruncatedError(
                    "LLM JSON output was truncated"
                )
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("LLM returned empty JSON content")
            return output_type.model_validate(json.loads(content))
        except (AttributeError, IndexError, KeyError, TypeError, json.JSONDecodeError, ValidationError) as error:
            raise ValueError("LLM response contract is invalid") from error

    async def _post(self, payload: dict[str, object]) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        if self._client is not None:
            return await self._client.post(
                self._endpoint, headers=headers, json=payload, timeout=self._timeout
            )
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            return await client.post(self._endpoint, headers=headers, json=payload)
