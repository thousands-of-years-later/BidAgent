from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TenderTopLevelSection(BaseModel):
    """供 LLM 选择的编号章节候选；TITLE 兜底项不代表真实目录层级。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    identifier: str
    title: str
    source_block_id: str


class BidDocumentSectionAnalysisStatus(StrEnum):
    """招标文件设备参数章节分析的持久化状态。"""

    QUEUED = "QUEUED"
    PARSING = "PARSING"
    SELECTING = "SELECTING"
    COMPLETED = "COMPLETED"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    FAILED = "FAILED"


class BidDocumentSectionFailureStage(StrEnum):
    """技术失败发生的受限阶段，不保存敏感异常详情。"""

    PARSER = "PARSER"
    DIRECTORY = "DIRECTORY"
    LLM = "LLM"


class BidDocumentSectionAnalysis(BaseModel):
    """一份招标文件唯一的设备参数章节分析快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    document_id: UUID
    status: BidDocumentSectionAnalysisStatus
    selected_section_identifier: str | None = None
    candidates: tuple[TenderTopLevelSection, ...] = ()
    page_count: int | None = None
    middle_json_object_key: str | None = None
    content_list_object_key: str | None = None
    document_ir_object_key: str | None = None
    llm_model_name: str | None = None
    prompt_version: str | None = None
    failure_stage: BidDocumentSectionFailureStage | None = None
    error_code: str | None = None
    version: int
    attempt_count: int
    lease_owner: str | None = None
    lease_until: datetime | None = None
    created_at: datetime
    updated_at: datetime
