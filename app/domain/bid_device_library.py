from __future__ import annotations

import unicodedata
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)


DEVICE_NAME_MAX_LENGTH = 255
DEVICE_FACT_KEY_MAX_LENGTH = 255
DEVICE_REVIEW_CODE_MAX_LENGTH = 128
VISION_MODEL_NAME_MAX_LENGTH = 128


class BidDeviceLibraryStatus(StrEnum):
    """招标设备信息库异步任务状态。"""

    QUEUED = "QUEUED"
    WAITING_FOR_SECTION = "WAITING_FOR_SECTION"
    EXTRACTING = "EXTRACTING"
    COMPLETED = "COMPLETED"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    FAILED = "FAILED"


class BidDeviceLibraryFailureStage(StrEnum):
    """技术失败所在的受限阶段。"""

    PARSER = "PARSER"
    ARTIFACT = "ARTIFACT"
    TYPOGRAPHY = "TYPOGRAPHY"
    LLM = "LLM"
    VISION = "VISION"
    PERSISTENCE = "PERSISTENCE"


class BidDeviceExtractionPath(StrEnum):
    TEXT_SEGMENTS = "TEXT_SEGMENTS"
    TABLE_FALLBACK = "TABLE_FALLBACK"


class BidDeviceFactKind(StrEnum):
    KEY_VALUE = "KEY_VALUE"
    STATEMENT = "STATEMENT"


class BidDeviceFactStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    CONFLICT = "CONFLICT"


def normalize_device_name(value: str) -> str:
    """仅为同文档合并生成稳定键，展示名称始终保留首次原文。"""
    normalized = unicodedata.normalize("NFKC", value)
    return " ".join(normalized.split()).casefold()


class TenderSourceReference(BaseModel):
    """设备名称或事实在解析原文中的精确位置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1)
    source_pointer: str = Field(min_length=1)
    physical_page_number: int | None = Field(default=None, ge=1)
    line_index: int | None = Field(default=None, ge=0)
    table_row: int | None = Field(default=None, ge=0)
    table_column: int | None = Field(default=None, ge=0)

    @field_validator("block_id", "source_pointer")
    @classmethod
    def reject_blank_reference(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source reference text must not be blank")
        return value


class BidDeviceReviewIssue(BaseModel):
    """不会泄露正文的人工复核原因及来源。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1, max_length=DEVICE_REVIEW_CODE_MAX_LENGTH)
    source_refs: tuple[TenderSourceReference, ...] = ()


class BidDeviceLibraryExtraction(BaseModel):
    """一份招标文件唯一的设备信息库任务快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    document_id: UUID
    status: BidDeviceLibraryStatus
    extraction_path: BidDeviceExtractionPath | None = None
    llm_model_name: str | None = None
    vision_model_name: str | None = Field(
        default=None,
        max_length=VISION_MODEL_NAME_MAX_LENGTH,
    )
    middle_json_object_key: str | None = None
    content_list_object_key: str | None = None
    document_ir_object_key: str | None = None
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    review_issues: tuple[str, ...] = ()
    failure_stage: BidDeviceLibraryFailureStage | None = None
    error_code: str | None = None
    version: int = Field(ge=1)
    generation: int = Field(ge=1)
    attempt_count: int = Field(ge=0)
    lease_owner: str | None = None
    lease_until: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def partial(self) -> bool:
        """人工复核任务可能同时发布其他已经完整验证的设备。"""
        return (
            self.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
            and bool(self.review_issues)
        )

    @model_validator(mode="after")
    def validate_state(self) -> "BidDeviceLibraryExtraction":
        if self.status in {
            BidDeviceLibraryStatus.COMPLETED,
            BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
        } and self.extraction_path is None:
            raise ValueError("finished semantic result requires extraction_path")
        if (self.lease_owner is None) != (self.lease_until is None):
            raise ValueError("lease owner and deadline must be both present or absent")
        if self.status is BidDeviceLibraryStatus.EXTRACTING:
            if self.lease_owner is None:
                raise ValueError("extracting task requires an active lease")
        elif self.lease_owner is not None:
            raise ValueError("only extracting task may retain a lease")
        if (
            self.status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
            and not self.review_issues
        ):
            raise ValueError("human review task requires at least one review code")
        if (
            self.status is BidDeviceLibraryStatus.COMPLETED
            and self.review_issues
        ):
            raise ValueError("completed task cannot retain review codes")
        if self.status is BidDeviceLibraryStatus.FAILED:
            if self.failure_stage is None or self.error_code is None:
                raise ValueError("failed extraction requires failure metadata")
        elif self.failure_stage is not None or self.error_code is not None:
            raise ValueError("non-failed extraction cannot contain failure metadata")
        return self


class TenderDevice(BaseModel):
    """招标文件中已完整验证并可对外发布的一台设备。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    extraction_id: UUID
    name: str = Field(min_length=1, max_length=DEVICE_NAME_MAX_LENGTH)
    sequence_no: int = Field(ge=1)
    source_refs: tuple[TenderSourceReference, ...] = Field(min_length=1)
    fact_count: int = Field(default=0, ge=0)

    @field_validator("name")
    @classmethod
    def reject_blank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("device names must not be blank")
        return value


class TenderDeviceFact(BaseModel):
    """设备库中一行严格来源于原文的原子事实。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    device_id: UUID
    sequence_no: int = Field(ge=1)
    kind: BidDeviceFactKind
    key_text: str | None = Field(default=None, max_length=DEVICE_FACT_KEY_MAX_LENGTH)
    value_text: str | None = None
    statement_text: str | None = None
    fact_status: BidDeviceFactStatus
    extraction_path: BidDeviceExtractionPath
    source_refs: tuple[TenderSourceReference, ...] = Field(min_length=1)

    @field_validator("key_text", "value_text", "statement_text")
    @classmethod
    def reject_blank_fact_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("fact text must not be blank")
        return value

    @model_validator(mode="after")
    def validate_fact_shape(self) -> "TenderDeviceFact":
        if self.kind is BidDeviceFactKind.KEY_VALUE:
            if not self.key_text or not self.value_text or self.statement_text is not None:
                raise ValueError("KEY_VALUE requires key/value and forbids statement")
        elif (
            not self.statement_text
            or self.key_text is not None
            or self.value_text is not None
        ):
            raise ValueError("STATEMENT requires statement and forbids key/value")
        return self

    @computed_field
    @property
    def fact_text(self) -> str:
        if self.kind is BidDeviceFactKind.KEY_VALUE:
            return f"{self.key_text}：{self.value_text}"
        return self.statement_text or ""
