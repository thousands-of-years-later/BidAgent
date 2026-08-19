from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class ProductProfileExtractionOutput(BaseModel):
    """LLM 对单个画像方面的严格 JSON 输出。"""

    model_config = ConfigDict(extra="forbid")

    content: str | None
    evidence_document_ids: list[str]

    @field_validator("content")
    @classmethod
    def normalize_optional_content(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("evidence_document_ids")
    @classmethod
    def require_distinct_ids(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value for value in normalized):
            raise ValueError("evidence document id must not be blank")
        if len(set(normalized)) != len(normalized):
            raise ValueError("evidence document ids must be distinct")
        return normalized

    @model_validator(mode="after")
    def require_content_evidence_pair(self) -> Self:
        if self.content is None and self.evidence_document_ids:
            raise ValueError("unknown extraction must not contain evidence")
        if self.content is not None and not self.evidence_document_ids:
            raise ValueError("profile extraction content requires evidence")
        return self
