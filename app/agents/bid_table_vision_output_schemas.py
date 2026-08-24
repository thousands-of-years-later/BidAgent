from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
