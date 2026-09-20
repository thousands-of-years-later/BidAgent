from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.bid_device_product_compliance import (
    COMPLIANCE_AGENT_RATIONALE_MAX_LENGTH,
    COMPLIANCE_QUOTE_MAX_LENGTH,
    COMPLIANCE_REASON_CODE_MAX_LENGTH,
    ComplianceAgentAction,
    ComplianceDecision,
)


class ComplianceAgentTurn(BaseModel):
    """Agent 单轮严格输出；各动作字段互斥，控制器仍需做证据校验。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: ComplianceAgentAction
    rationale: str = Field(min_length=1, max_length=COMPLIANCE_AGENT_RATIONALE_MAX_LENGTH)
    search_query: str | None = Field(default=None, max_length=COMPLIANCE_QUOTE_MAX_LENGTH)
    requirement_operator: str | None = None
    requirement_value: Decimal | None = None
    requirement_lower: Decimal | None = None
    requirement_upper: Decimal | None = None
    requirement_unit: str | None = None
    product_lower: Decimal | None = None
    product_upper: Decimal | None = None
    product_unit: str | None = None
    decision: ComplianceDecision | None = None
    product_source_ids: tuple[UUID, ...] = ()
    product_quote: str | None = Field(default=None, max_length=COMPLIANCE_QUOTE_MAX_LENGTH)
    reason_code: str | None = Field(default=None, max_length=COMPLIANCE_REASON_CODE_MAX_LENGTH)

    @field_validator(
        "requirement_value",
        "requirement_lower",
        "requirement_upper",
        "product_lower",
        "product_upper",
        mode="before",
    )
    @classmethod
    def require_finite_decimals(cls, value: object | None) -> Decimal | None:
        if value is None:
            return None
        try:
            converted = Decimal(str(value))
        except (InvalidOperation, ValueError) as error:
            raise ValueError("agent numeric value must be a finite decimal") from error
        if not converted.is_finite():
            raise ValueError("agent numeric value must be a finite decimal")
        return converted

    @model_validator(mode="after")
    def validate_action_shape(self) -> Self:
        has_numeric = any(
            value is not None
            for value in (
                self.requirement_operator,
                self.requirement_value,
                self.requirement_lower,
                self.requirement_upper,
                self.requirement_unit,
                self.product_lower,
                self.product_upper,
                self.product_unit,
            )
        )
        if self.action is ComplianceAgentAction.SEARCH_PRODUCT_EVIDENCE:
            if not self.search_query or has_numeric or self.decision is not None:
                raise ValueError("search action requires only a query")
        elif self.action is ComplianceAgentAction.COMPARE_NUMERIC:
            required = (
                self.requirement_operator,
                self.requirement_unit,
                self.product_lower,
                self.product_upper,
                self.product_unit,
                self.product_quote,
            )
            if (
                any(value is None for value in required)
                or not self.product_source_ids
                or self.decision is not None
                or self.search_query is not None
            ):
                raise ValueError("numeric comparison action is incomplete")
            if self.requirement_operator == "RANGE":
                if (
                    self.requirement_value is not None
                    or self.requirement_lower is None
                    or self.requirement_upper is None
                ):
                    raise ValueError("numeric range action has an invalid shape")
            elif (
                self.requirement_value is None
                or self.requirement_lower is not None
                or self.requirement_upper is not None
            ):
                raise ValueError("numeric scalar action has an invalid shape")
        elif self.action is ComplianceAgentAction.COMPARE_NON_NUMERIC:
            if (
                self.decision is None
                or self.reason_code is None
                or has_numeric
                or self.search_query is not None
            ):
                raise ValueError("non-numeric comparison action is incomplete")
        else:
            if (
                self.decision is None
                or self.reason_code is None
                or has_numeric
                or self.search_query is not None
            ):
                raise ValueError("finish action is incomplete")

        if self.decision not in {None, ComplianceDecision.UNKNOWN}:
            if not self.product_source_ids or not self.product_quote:
                raise ValueError("conclusive action requires product evidence")
        if len(set(self.product_source_ids)) != len(self.product_source_ids):
            raise ValueError("agent product source ids must be distinct")
        return self

