from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


PRODUCT_CATEGORY_UNKNOWN_OUTPUT = "UNKNOWN"


class ProductCategoryDisambiguationOutput(BaseModel):
    """易混边界 LLM 的严格 JSON 输出，只承载结论与白名单证据。"""

    model_config = ConfigDict(extra="forbid")

    decision: str = Field(min_length=1)
    evidence_document_ids: list[str]

    @field_validator("decision")
    @classmethod
    def normalize_decision(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("category disambiguation decision must not be blank")
        return (
            PRODUCT_CATEGORY_UNKNOWN_OUTPUT
            if normalized.casefold() == PRODUCT_CATEGORY_UNKNOWN_OUTPUT.casefold()
            else normalized
        )

    @field_validator("evidence_document_ids")
    @classmethod
    def normalize_evidence_ids(cls, values: list[str]) -> list[str]:
        normalized = [value.strip() for value in values]
        if any(not value for value in normalized):
            raise ValueError("category evidence document id must not be blank")
        if len(set(normalized)) != len(normalized):
            raise ValueError("category evidence document ids must be distinct")
        return normalized

    @model_validator(mode="after")
    def require_decision_evidence_contract(self) -> Self:
        if self.decision == PRODUCT_CATEGORY_UNKNOWN_OUTPUT:
            if self.evidence_document_ids:
                raise ValueError("UNKNOWN decision must not claim evidence")
        elif not self.evidence_document_ids:
            raise ValueError("category decision requires evidence")
        return self

    def validate_for_candidates(
        self,
        *,
        allowed_category_names: tuple[str, str],
        allowed_document_ids: tuple[str, ...],
    ) -> Self:
        """把动态类别名和证据 ID 限制在本次调用的明确白名单内。"""
        if (
            len(set(allowed_category_names)) != 2
            or any(not item.strip() for item in allowed_category_names)
        ):
            raise ValueError("disambiguation requires two distinct candidate categories")
        if self.decision != PRODUCT_CATEGORY_UNKNOWN_OUTPUT and (
            self.decision not in allowed_category_names
        ):
            raise ValueError("LLM decision is not a candidate category")
        allowed_ids = set(allowed_document_ids)
        if any(item not in allowed_ids for item in self.evidence_document_ids):
            raise ValueError("LLM evidence is outside the retrieval whitelist")
        return self
