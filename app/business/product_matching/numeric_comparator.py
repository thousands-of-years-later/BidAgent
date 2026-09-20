from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.bid_device_product_compliance import ComplianceDecision


NumericOperator = Literal[">", ">=", "<", "<=", "=", "RANGE"]
NUMERIC_REASON_SATISFIED = "NUMERIC_CONSTRAINT_SATISFIED"
NUMERIC_REASON_NOT_SATISFIED = "NUMERIC_CONSTRAINT_NOT_SATISFIED"
NUMERIC_REASON_INCOMPATIBLE_UNITS = "INCOMPATIBLE_UNITS"


def _finite_decimal(value: object) -> Decimal:
    """统一拒绝 NaN 和无穷值，避免比较产生非确定结果。"""
    try:
        converted = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("numeric value must be a finite decimal") from error
    if not converted.is_finite():
        raise ValueError("numeric value must be a finite decimal")
    return converted


def _normalized_unit(value: str) -> str:
    normalized = value.strip().casefold()
    if not normalized:
        raise ValueError("numeric unit must not be blank")
    return normalized


class NumericConstraint(BaseModel):
    """从设备要求中结构化出的标量约束或必须覆盖的能力区间。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operator: NumericOperator
    value: Decimal | None = None
    lower: Decimal | None = None
    upper: Decimal | None = None
    unit: str = Field(min_length=1)

    @field_validator("value", "lower", "upper", mode="before")
    @classmethod
    def validate_decimal(cls, value: object | None) -> Decimal | None:
        return None if value is None else _finite_decimal(value)

    @field_validator("unit")
    @classmethod
    def normalize_unit(cls, value: str) -> str:
        return _normalized_unit(value)

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if self.operator == "RANGE":
            if self.value is not None or self.lower is None or self.upper is None:
                raise ValueError("range constraint requires only lower and upper")
            if self.lower > self.upper:
                raise ValueError("numeric range lower bound must not exceed upper bound")
        elif self.value is None or self.lower is not None or self.upper is not None:
            raise ValueError("scalar constraint requires only value")
        return self


class NumericInterval(BaseModel):
    """产品明确声明的一个标量值或能力区间，边界均为闭区间。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lower: Decimal
    upper: Decimal
    unit: str = Field(min_length=1)

    @field_validator("lower", "upper", mode="before")
    @classmethod
    def validate_decimal(cls, value: object) -> Decimal:
        return _finite_decimal(value)

    @field_validator("unit")
    @classmethod
    def normalize_unit(cls, value: str) -> str:
        return _normalized_unit(value)

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        if self.lower > self.upper:
            raise ValueError("numeric interval lower bound must not exceed upper bound")
        return self


class NumericComparisonResult(BaseModel):
    """纯程序比较结果，保留实际参与运算的规范化数值。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: ComplianceDecision
    reason_code: str
    normalized_requirement: NumericConstraint
    normalized_product: NumericInterval


def compare_numeric_requirement(
    requirement: NumericConstraint,
    product: NumericInterval,
) -> NumericComparisonResult:
    """用 Decimal 执行边界比较；单位转换必须在调用本函数前完成。"""
    if requirement.unit != product.unit:
        return NumericComparisonResult(
            decision=ComplianceDecision.UNKNOWN,
            reason_code=NUMERIC_REASON_INCOMPATIBLE_UNITS,
            normalized_requirement=requirement,
            normalized_product=product,
        )

    if requirement.operator == "RANGE":
        assert requirement.lower is not None and requirement.upper is not None
        satisfied = (
            product.lower <= requirement.lower
            and product.upper >= requirement.upper
        )
    else:
        assert requirement.value is not None
        scalar = requirement.value
        if requirement.operator == ">=":
            satisfied = product.lower >= scalar
        elif requirement.operator == ">":
            satisfied = product.lower > scalar
        elif requirement.operator == "<=":
            satisfied = product.upper <= scalar
        elif requirement.operator == "<":
            satisfied = product.upper < scalar
        else:
            satisfied = product.lower == scalar == product.upper

    return NumericComparisonResult(
        decision=(
            ComplianceDecision.SATISFIED
            if satisfied
            else ComplianceDecision.NOT_SATISFIED
        ),
        reason_code=(
            NUMERIC_REASON_SATISFIED
            if satisfied
            else NUMERIC_REASON_NOT_SATISFIED
        ),
        normalized_requirement=requirement,
        normalized_product=product,
    )
