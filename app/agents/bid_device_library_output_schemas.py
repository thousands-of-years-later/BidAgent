from __future__ import annotations

import unicodedata
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.bid_device_library import BidDeviceFactKind


def _semantic_comparison_text(value: str) -> str:
    """生成只用于键值等价判断的文本，不改变最终保存的原文。"""
    # NFKC 收敛全半角等兼容字符，移除全部 Unicode 空白并折叠大小写，防止模型仅靠
    # 格式差异把同一整句伪装成两个业务字段；返回模型仍保留原始字符串供来源校验。
    normalized = unicodedata.normalize("NFKC", value)
    return "".join(normalized.split()).casefold()


class TableParameterVerdict(StrEnum):
    CONTAINS_PARAMETERS = "CONTAINS_PARAMETERS"
    DOES_NOT_CONTAIN = "DOES_NOT_CONTAIN"
    UNKNOWN = "UNKNOWN"


class CrossReferenceVerdict(StrEnum):
    """参数表第二逻辑行是否引用其他位置的强制二态结论。"""

    HAS_REFERENCE = "HAS_REFERENCE"
    NO_REFERENCE = "NO_REFERENCE"


class DeviceLineResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_id: str = Field(min_length=1)
    device_names: tuple[str, ...] = ()

    @field_validator("device_names")
    @classmethod
    def validate_names(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        stripped = tuple(value.strip() for value in values)
        if any(not value for value in stripped) or len(set(stripped)) != len(stripped):
            raise ValueError("device names must be non-blank and distinct")
        return stripped


class DeviceLineIdentificationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: tuple[DeviceLineResult, ...]

    @model_validator(mode="after")
    def validate_unique_lines(self) -> "DeviceLineIdentificationOutput":
        ids = tuple(item.line_id for item in self.lines)
        if len(set(ids)) != len(ids):
            raise ValueError("line ids must be distinct")
        return self


class TableDeviceCellResult(BaseModel):
    """单个“设备名称”关键词格的设备原文识别结果。"""

    model_config = ConfigDict(extra="forbid")

    cell_id: str = Field(min_length=1)
    device_names: tuple[str, ...] = ()

    @field_validator("device_names")
    @classmethod
    def validate_names(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        stripped = tuple(value.strip() for value in values)
        if any(not value for value in stripped) or len(set(stripped)) != len(stripped):
            raise ValueError("device names must be non-blank and distinct")
        return stripped


class TableDeviceCellIdentificationOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cells: tuple[TableDeviceCellResult, ...]

    @model_validator(mode="after")
    def validate_unique_cells(self) -> "TableDeviceCellIdentificationOutput":
        ids = tuple(item.cell_id for item in self.cells)
        if len(set(ids)) != len(ids):
            raise ValueError("cell ids must be distinct")
        return self


class AtomicFactOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: BidDeviceFactKind
    key_text: str | None = None
    value_text: str | None = None
    statement_text: str | None = None
    source_ids: tuple[str, ...] = Field(min_length=1)

    @field_validator("key_text", "value_text", "statement_text")
    @classmethod
    def reject_blank_fact_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("fact text must not be blank")
        return value

    @model_validator(mode="after")
    def validate_shape(self) -> "AtomicFactOutput":
        if len(set(self.source_ids)) != len(self.source_ids):
            raise ValueError("source ids must be distinct")
        if self.kind is BidDeviceFactKind.KEY_VALUE:
            if not self.key_text or not self.value_text or self.statement_text is not None:
                raise ValueError("KEY_VALUE requires key/value only")
            if _semantic_comparison_text(self.key_text) == _semantic_comparison_text(
                self.value_text
            ):
                raise ValueError("KEY_VALUE key and value must be semantically distinct")
        elif (
            not self.statement_text
            or self.key_text is not None
            or self.value_text is not None
        ):
            raise ValueError("STATEMENT requires statement only")
        return self


class SegmentFactExtractionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: tuple[AtomicFactOutput, ...] = ()


class TableHeaderAssessmentOutput(BaseModel):
    """表头是否包含具体参数的三态结论，不要求模型承担证据定位。"""

    model_config = ConfigDict(extra="forbid")

    verdict: TableParameterVerdict


class TableCrossReferenceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: CrossReferenceVerdict


class TableDeviceNameOutput(BaseModel):
    """参数表中一台设备的原文名称及其唯一逻辑行定位。"""

    model_config = ConfigDict(extra="forbid")

    device_name: str = Field(min_length=1)
    row_index: int = Field(ge=1)
    source_cell_ids: tuple[str, ...] = Field(min_length=1)

    @field_validator("device_name")
    @classmethod
    def strip_device_name(cls, value: str) -> str:
        return value.strip()

    @field_validator("source_cell_ids")
    @classmethod
    def validate_source_cells(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values):
            raise ValueError("device source cell ids must be distinct")
        return values


class TableDeviceNameExtractionOutput(BaseModel):
    """表格设备名识别结果；空数组表示业务 UNKNOWN。"""

    model_config = ConfigDict(extra="forbid")

    devices: tuple[TableDeviceNameOutput, ...] = ()

    @model_validator(mode="after")
    def validate_unique_device_rows(self) -> "TableDeviceNameExtractionOutput":
        rows = tuple(item.row_index for item in self.devices)
        if len(set(rows)) != len(rows):
            raise ValueError("device rows must be distinct")
        return self
