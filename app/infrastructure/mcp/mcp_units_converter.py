from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from pydantic import SecretStr


MCP_UNITS_TOOL_NAME = "convert"
MCP_UNITS_RESULT_FIELD = "result"
MCP_UNITS_INCOMPATIBLE_ERROR_CODE = "INCOMPATIBLE_UNITS"
MCP_UNITS_EXPECTED_ARGUMENTS = frozenset({"value", "from_unit", "to_unit"})
DEFAULT_MCP_UNITS_TIMEOUT_SECONDS = 10.0
DEFAULT_MCP_UNITS_MAX_RETRIES = 2
DEFAULT_MCP_UNITS_RETRY_BACKOFF_SECONDS = 0.25
MCP_UNITS_BACKOFF_BASE = 2


class UnitConversionContractError(RuntimeError):
    """远程服务暴露的工具或结果不再符合本地固定契约。"""


class UnitConversionServiceError(RuntimeError):
    """远程 MCP 传输或工具执行发生技术失败。"""


class McpClientLike(Protocol):
    async def list_tools(self) -> Any: ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, object],
        read_timeout_seconds: float,
    ) -> Any: ...


McpClientFactory = Callable[[], AbstractAsyncContextManager[McpClientLike]]


class McpUnitsConverter:
    """Streamable HTTP 单位客户端；忽略 MCP 返回的文本、资源和指令。"""

    def __init__(
        self,
        *,
        endpoint_url: str,
        bearer_token: SecretStr | None = None,
        timeout_seconds: float = DEFAULT_MCP_UNITS_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MCP_UNITS_MAX_RETRIES,
        retry_backoff_seconds: float = DEFAULT_MCP_UNITS_RETRY_BACKOFF_SECONDS,
        client_factory: McpClientFactory | None = None,
    ) -> None:
        endpoint = endpoint_url.strip()
        if not endpoint:
            raise ValueError("MCP units endpoint must not be blank")
        if timeout_seconds <= 0 or max_retries < 0 or retry_backoff_seconds < 0:
            raise ValueError("MCP units retry configuration is invalid")
        self._endpoint_url = endpoint
        self._bearer_token = bearer_token
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._client_factory = client_factory or self._build_client

    async def convert(
        self,
        *,
        value: Decimal,
        from_unit: str,
        to_unit: str,
    ) -> Decimal:
        """执行一次幂等换算；仅传输有限数值并只读取 structuredContent。"""
        source_unit = from_unit.strip()
        target_unit = to_unit.strip()
        if not value.is_finite() or not source_unit or not target_unit:
            raise ValueError("unit conversion input is invalid")
        wire_value = float(value)
        if not math.isfinite(wire_value):
            raise ValueError("unit conversion value exceeds the JSON number range")

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                async with self._client_factory() as client:
                    await self._validate_tool_contract(client)
                    response = await client.call_tool(
                        MCP_UNITS_TOOL_NAME,
                        {
                            "value": wire_value,
                            "from_unit": source_unit,
                            "to_unit": target_unit,
                        },
                        self._timeout_seconds,
                    )
                    return self._parse_result(response)
            except (TimeoutError, httpx2.TransportError, MCPError) as error:
                last_error = error
                if attempt < self._max_retries:
                    await asyncio.sleep(
                        self._retry_backoff_seconds
                        * (MCP_UNITS_BACKOFF_BASE**attempt)
                    )
                    continue
                break
        raise UnitConversionServiceError(
            "MCP units service did not respond within the retry budget"
        ) from last_error

    async def _validate_tool_contract(self, client: McpClientLike) -> None:
        listing = await client.list_tools()
        matching = [
            tool
            for tool in getattr(listing, "tools", ())
            if getattr(tool, "name", None) == MCP_UNITS_TOOL_NAME
        ]
        if len(matching) != 1:
            raise UnitConversionContractError(
                "MCP units service must expose exactly one convert tool"
            )
        schema = getattr(matching[0], "input_schema", None)
        if not isinstance(schema, dict):
            raise UnitConversionContractError("MCP convert input schema is missing")
        properties = schema.get("properties")
        required = schema.get("required")
        if (
            schema.get("type") != "object"
            or not isinstance(properties, dict)
            or set(properties) != MCP_UNITS_EXPECTED_ARGUMENTS
            or set(required or ()) != MCP_UNITS_EXPECTED_ARGUMENTS
            or schema.get("additionalProperties") is not False
            or properties.get("value", {}).get("type") != "number"
            or properties.get("from_unit", {}).get("type") != "string"
            or properties.get("to_unit", {}).get("type") != "string"
        ):
            raise UnitConversionContractError(
                "MCP convert input schema does not match the pinned contract"
            )

    @staticmethod
    def _parse_result(response: Any) -> Decimal:
        structured = getattr(response, "structured_content", None)
        if getattr(response, "is_error", False):
            if (
                isinstance(structured, dict)
                and structured.get("error_code") == MCP_UNITS_INCOMPATIBLE_ERROR_CODE
            ):
                raise ValueError("incompatible units")
            raise UnitConversionServiceError("MCP convert tool returned an error")
        if not isinstance(structured, dict):
            raise UnitConversionContractError(
                "MCP convert result must use structuredContent"
            )
        raw_result = structured.get(MCP_UNITS_RESULT_FIELD)
        if isinstance(raw_result, bool) or not isinstance(
            raw_result,
            (str, int, float, Decimal),
        ):
            raise UnitConversionContractError("MCP convert result is not numeric")
        try:
            result = Decimal(str(raw_result))
        except (InvalidOperation, ValueError) as error:
            raise UnitConversionContractError(
                "MCP convert result is not numeric"
            ) from error
        if not result.is_finite():
            raise UnitConversionContractError("MCP convert result must be finite")
        return result

    @asynccontextmanager
    async def _build_client(self) -> AsyncIterator[McpClientLike]:
        headers: dict[str, str] = {}
        if self._bearer_token is not None:
            headers["Authorization"] = (
                f"Bearer {self._bearer_token.get_secret_value()}"
            )
        timeout = httpx2.Timeout(self._timeout_seconds)
        async with httpx2.AsyncClient(headers=headers, timeout=timeout) as http_client:
            transport = streamable_http_client(
                self._endpoint_url,
                http_client=http_client,
            )
            async with Client(
                transport,
                read_timeout_seconds=self._timeout_seconds,
                sampling_callback=None,
                elicitation_callback=None,
                list_roots_callback=None,
            ) as client:
                yield client
