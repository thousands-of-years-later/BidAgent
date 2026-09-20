from __future__ import annotations

import unicodedata

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.bid_device_library import BidDeviceFactKind, normalize_device_name


VISUAL_EVIDENCE_MAX_CHARACTERS = 2_000


class VisionTableDeviceName(BaseModel):
    """视觉模型返回的一台设备及其原表格块局部行号。"""

    model_config = ConfigDict(extra="forbid")

    device_name: str = Field(min_length=1)
    source_block_id: str = Field(min_length=1)
    source_row_index: int = Field(ge=1)

    @field_validator("device_name", "source_block_id")
    @classmethod
    def strip_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("vision text fields must not be blank")
        return stripped


class VisionTableDeviceNameOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    devices: tuple[VisionTableDeviceName, ...] = ()


def _visible_comparison_text(value: str) -> str:
    """只为来源逐字包含校验收敛兼容字符和空白，不改写最终事实。"""
    return "".join(unicodedata.normalize("NFKC", value).split())


class VisionTableFact(BaseModel):
    """视觉模型从单张原表图中逐字读出的原子参数和原文证据。"""

    model_config = ConfigDict(extra="forbid")

    kind: BidDeviceFactKind
    key_text: str | None = None
    value_text: str | None = None
    statement_text: str | None = None
    source_block_id: str = Field(min_length=1)
    rendered_page_number: int = Field(ge=1)
    evidence_text: str = Field(min_length=1, max_length=VISUAL_EVIDENCE_MAX_CHARACTERS)

    @model_validator(mode="after")
    def validate_original_evidence(self) -> "VisionTableFact":
        evidence = _visible_comparison_text(self.evidence_text)
        if not evidence:
            raise ValueError("visual fact evidence must contain visible text")
        if self.kind is BidDeviceFactKind.KEY_VALUE:
            if not self.key_text or not self.value_text or self.statement_text is not None:
                raise ValueError("visual KEY_VALUE requires key and value only")
            fields = (self.key_text, self.value_text)
        else:
            if not self.statement_text or self.key_text is not None or self.value_text is not None:
                raise ValueError("visual STATEMENT requires statement only")
            fields = (self.statement_text,)
        if any(
            not (normalized := _visible_comparison_text(field))
            or normalized not in evidence
            for field in fields
        ):
            raise ValueError("visual fact is absent from its quoted evidence")
        return self


class VisionTableParameterDevice(BaseModel):
    """同一视觉表格内的一台设备及其可追溯参数。"""

    model_config = ConfigDict(extra="forbid")

    device_name: str = Field(min_length=1)
    facts: tuple[VisionTableFact, ...] = ()

    @field_validator("device_name")
    @classmethod
    def strip_device_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("visual device name must not be blank")
        return stripped


class VisionTableParameterOutput(BaseModel):
    """空设备数组表示视觉证据不足，需要业务复核。"""

    model_config = ConfigDict(extra="forbid")

    devices: tuple[VisionTableParameterDevice, ...] = ()

    @model_validator(mode="after")
    def validate_unique_devices(self) -> "VisionTableParameterOutput":
        names = tuple(normalize_device_name(item.device_name) for item in self.devices)
        if len(names) != len(set(names)):
            raise ValueError("visual result contains duplicate devices")
        return self
