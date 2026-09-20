from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.agents.bid_device_product_compliance_output_schemas import ComplianceAgentTurn


@runtime_checkable
class BidDeviceProductComplianceAgent(Protocol):
    """只选择下一动作，不拥有检索、换算或最终证据校验权限。"""

    @property
    def model_name(self) -> str: ...

    async def next_action(self, context: object) -> ComplianceAgentTurn: ...

