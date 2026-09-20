from __future__ import annotations

from decimal import Decimal
from typing import Protocol, runtime_checkable


@runtime_checkable
class UnitConverter(Protocol):
    """远程单位服务的最小可信契约。"""

    async def convert(
        self,
        *,
        value: Decimal,
        from_unit: str,
        to_unit: str,
    ) -> Decimal: ...

