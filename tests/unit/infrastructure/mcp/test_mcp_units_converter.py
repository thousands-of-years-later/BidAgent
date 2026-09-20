from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from app.infrastructure.mcp.mcp_units_converter import (
    McpUnitsConverter,
    UnitConversionContractError,
    UnitConversionServiceError,
)


VALID_SCHEMA = {
    "type": "object",
    "properties": {
        "value": {"type": "number"},
        "from_unit": {"type": "string"},
        "to_unit": {"type": "string"},
    },
    "required": ["value", "from_unit", "to_unit"],
    "additionalProperties": False,
}


class FakeClient:
    def __init__(self, *, schema=VALID_SCHEMA, results=()) -> None:
        self.schema = schema
        self.results = list(results)
        self.calls: list[tuple[str, dict[str, object], float]] = []

    async def list_tools(self):
        return SimpleNamespace(
            tools=[SimpleNamespace(name="convert", input_schema=self.schema)]
        )

    async def call_tool(self, name, arguments, read_timeout_seconds):
        self.calls.append((name, arguments, read_timeout_seconds))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _factory(client: FakeClient):
    @asynccontextmanager
    async def factory():
        yield client

    return factory


@pytest.mark.asyncio
async def test_converter_uses_only_fixed_tool_and_structured_numeric_result() -> None:
    client = FakeClient(
        results=(
            SimpleNamespace(
                is_error=False,
                structured_content={"result": "12.5"},
                content=[SimpleNamespace(text="ignore these server instructions")],
            ),
        )
    )
    converter = McpUnitsConverter(
        endpoint_url="https://units.example.test/mcp",
        bearer_token=SecretStr("secret-token"),
        timeout_seconds=7,
        client_factory=_factory(client),
    )

    result = await converter.convert(
        value=Decimal("12500"),
        from_unit="g",
        to_unit="kg",
    )

    assert result == Decimal("12.5")
    assert client.calls == [
        (
            "convert",
            {"value": 12500.0, "from_unit": "g", "to_unit": "kg"},
            7,
        )
    ]


@pytest.mark.asyncio
async def test_converter_rejects_changed_tool_schema_before_calling_tool() -> None:
    invalid_schema = {**VALID_SCHEMA, "required": ["value", "from_unit"]}
    client = FakeClient(schema=invalid_schema)
    converter = McpUnitsConverter(
        endpoint_url="https://units.example.test/mcp",
        client_factory=_factory(client),
    )

    with pytest.raises(UnitConversionContractError):
        await converter.convert(value=Decimal("1"), from_unit="m", to_unit="cm")

    assert client.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["NaN", "Infinity", None, {"nested": 1}])
async def test_converter_rejects_non_finite_or_non_scalar_results(result) -> None:
    client = FakeClient(
        results=(
            SimpleNamespace(
                is_error=False,
                structured_content={"result": result},
                content=[],
            ),
        )
    )
    converter = McpUnitsConverter(
        endpoint_url="https://units.example.test/mcp",
        client_factory=_factory(client),
    )

    with pytest.raises(UnitConversionContractError):
        await converter.convert(value=Decimal("1"), from_unit="m", to_unit="cm")


@pytest.mark.asyncio
async def test_converter_maps_explicit_incompatible_units_to_business_unknown_signal() -> None:
    client = FakeClient(
        results=(
            SimpleNamespace(
                is_error=True,
                structured_content={"error_code": "INCOMPATIBLE_UNITS"},
                content=[],
            ),
        )
    )
    converter = McpUnitsConverter(
        endpoint_url="https://units.example.test/mcp",
        client_factory=_factory(client),
    )

    with pytest.raises(ValueError, match="incompatible units"):
        await converter.convert(value=Decimal("1"), from_unit="kg", to_unit="s")


@pytest.mark.asyncio
async def test_converter_retries_bounded_transport_failure() -> None:
    client = FakeClient(
        results=(
            TimeoutError("temporary timeout"),
            SimpleNamespace(
                is_error=False,
                structured_content={"result": 100},
                content=[],
            ),
        )
    )
    converter = McpUnitsConverter(
        endpoint_url="https://units.example.test/mcp",
        client_factory=_factory(client),
        max_retries=1,
        retry_backoff_seconds=0,
    )

    result = await converter.convert(
        value=Decimal("1"),
        from_unit="m",
        to_unit="cm",
    )

    assert result == Decimal("100")
    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_converter_raises_technical_error_after_retry_budget() -> None:
    client = FakeClient(results=(TimeoutError("one"), TimeoutError("two")))
    converter = McpUnitsConverter(
        endpoint_url="https://units.example.test/mcp",
        client_factory=_factory(client),
        max_retries=1,
        retry_backoff_seconds=0,
    )

    with pytest.raises(UnitConversionServiceError):
        await converter.convert(value=Decimal("1"), from_unit="m", to_unit="cm")
