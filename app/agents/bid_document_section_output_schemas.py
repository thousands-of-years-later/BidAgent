from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


UNKNOWN_SECTION_IDENTIFIER = "UNKNOWN"


class BidDocumentSectionSelectionOutput(BaseModel):
    """LLM 只能返回一个原始目录标识或 UNKNOWN。"""

    model_config = ConfigDict(extra="forbid")

    section_identifier: str

    @field_validator("section_identifier")
    @classmethod
    def require_non_blank_identifier(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("section_identifier must not be blank")
        return stripped

