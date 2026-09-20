from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


COMPLIANCE_ERROR_CODE_MAX_LENGTH = 128
COMPLIANCE_REASON_CODE_MAX_LENGTH = 128
COMPLIANCE_QUOTE_MAX_LENGTH = 2000
COMPLIANCE_AGENT_RATIONALE_MAX_LENGTH = 4000


class ComplianceDecision(StrEnum):
    """单条设备要求相对于一个产品的保守三态结论。"""

    SATISFIED = "SATISFIED"
    NOT_SATISFIED = "NOT_SATISFIED"
    UNKNOWN = "UNKNOWN"


class ProductComplianceVerdict(StrEnum):
    """一个产品覆盖设备全部要求后的结论。"""

    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class DeviceComplianceVerdict(StrEnum):
    """同类别候选产品集合对一台设备的结论。"""

    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class ComplianceAnalysisStatus(StrEnum):
    """设备级匹配批次状态；过期数据不能继续代表当前输入。"""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    STALE = "STALE"


class ComplianceProductTaskStatus(StrEnum):
    """每个候选产品的独立租约任务状态。"""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ComplianceFailureStage(StrEnum):
    """技术失败阶段；证据不足和单位不兼容不是技术失败。"""

    SNAPSHOT = "SNAPSHOT"
    RETRIEVAL = "RETRIEVAL"
    EMBEDDING = "EMBEDDING"
    RERANK = "RERANK"
    AGENT = "AGENT"
    UNIT_CONVERSION = "UNIT_CONVERSION"
    PERSISTENCE = "PERSISTENCE"


class ComplianceComparisonKind(StrEnum):
    NUMERIC = "NUMERIC"
    NON_NUMERIC = "NON_NUMERIC"


class ComplianceRequirementStatus(StrEnum):
    """招标原子事实自身是否可作为确定要求。"""

    CONFIRMED = "CONFIRMED"
    CONFLICT = "CONFLICT"


class ComplianceAgentAction(StrEnum):
    """模型可以选择但必须由程序白名单执行的动作。"""

    SEARCH_PRODUCT_EVIDENCE = "SEARCH_PRODUCT_EVIDENCE"
    COMPARE_NUMERIC = "COMPARE_NUMERIC"
    COMPARE_NON_NUMERIC = "COMPARE_NON_NUMERIC"
    FINISH = "FINISH"


class ComplianceReviewSource(StrEnum):
    MACHINE = "MACHINE"
    HUMAN = "HUMAN"


class ComplianceEvidence(BaseModel):
    """结论的双侧证据；产品引用必须由服务端白名单校验所有权。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tender_fact_id: UUID
    product_source_ids: tuple[UUID, ...] = Field(min_length=1)
    product_quote: str = Field(min_length=1, max_length=COMPLIANCE_QUOTE_MAX_LENGTH)

    @field_validator("product_source_ids")
    @classmethod
    def require_distinct_sources(cls, value: tuple[UUID, ...]) -> tuple[UUID, ...]:
        if len(set(value)) != len(value):
            raise ValueError("product evidence source ids must be distinct")
        return value

    @field_validator("product_quote")
    @classmethod
    def reject_blank_quote(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("product evidence quote must not be blank")
        return normalized


class ComplianceRequirement(BaseModel):
    """传给产品匹配 Agent 的一条招标设备原子要求。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_id: UUID
    text: str = Field(min_length=1, max_length=COMPLIANCE_QUOTE_MAX_LENGTH)
    status: ComplianceRequirementStatus = ComplianceRequirementStatus.CONFIRMED

    @field_validator("text")
    @classmethod
    def reject_blank_requirement(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("compliance requirement must not be blank")
        return normalized


class ProductEvidenceSnippet(BaseModel):
    """控制器允许 Agent 引用的一条产品 KV 或全文召回证据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: UUID
    text: str = Field(min_length=1, max_length=COMPLIANCE_QUOTE_MAX_LENGTH)
    source_pointer: str = Field(min_length=1, max_length=COMPLIANCE_QUOTE_MAX_LENGTH)

    @field_validator("text", "source_pointer")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("product evidence text must not be blank")
        return normalized


class ComplianceRequirementResult(BaseModel):
    """单条要求当前有效结论，机器结果可被追加式人工复核覆盖。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_id: UUID
    comparison_kind: ComplianceComparisonKind
    machine_decision: ComplianceDecision
    final_decision: ComplianceDecision
    decision_source: ComplianceReviewSource = ComplianceReviewSource.MACHINE
    reason_code: str = Field(min_length=1, max_length=COMPLIANCE_REASON_CODE_MAX_LENGTH)
    evidence: ComplianceEvidence | None = None
    rationale: str = Field(min_length=1, max_length=COMPLIANCE_AGENT_RATIONALE_MAX_LENGTH)

    @model_validator(mode="after")
    def require_evidence_for_conclusive_result(self) -> Self:
        if (
            self.final_decision is not ComplianceDecision.UNKNOWN
            and self.evidence is None
        ):
            raise ValueError("conclusive compliance result requires two-sided evidence")
        if (
            self.decision_source is ComplianceReviewSource.MACHINE
            and self.final_decision is not self.machine_decision
        ):
            raise ValueError("machine result cannot differ from machine decision")
        return self


class ComplianceAgentStep(BaseModel):
    """一次受控动作的审计记录，不包含模型密钥或未采用的原始响应。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requirement_fact_id: UUID
    sequence_no: int = Field(ge=1)
    action: ComplianceAgentAction
    rationale: str = Field(min_length=1, max_length=COMPLIANCE_AGENT_RATIONALE_MAX_LENGTH)
    observation_code: str = Field(min_length=1, max_length=COMPLIANCE_REASON_CODE_MAX_LENGTH)


class ProductComplianceEvaluation(BaseModel):
    """一个候选产品对全部设备要求的完整机器运行结果。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID
    verdict: ProductComplianceVerdict
    requirement_results: tuple[ComplianceRequirementResult, ...]
    steps: tuple[ComplianceAgentStep, ...]
    agent_model: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_aggregate(self) -> Self:
        calculated = aggregate_product_verdict(
            tuple(item.final_decision for item in self.requirement_results)
        )
        if calculated is not self.verdict:
            raise ValueError("product compliance verdict is inconsistent")
        return self


class ComplianceAnalysis(BaseModel):
    """一台设备的一次显式匹配批次当前快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    document_id: UUID
    device_id: UUID
    category_id: UUID
    status: ComplianceAnalysisStatus
    verdict: DeviceComplianceVerdict = DeviceComplianceVerdict.UNKNOWN
    passing_product_ids: tuple[UUID, ...] = ()
    device_input_fingerprint: str = Field(min_length=64, max_length=64)
    product_scope_fingerprint: str = Field(min_length=64, max_length=64)
    version: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime


class ComplianceRequirementView(BaseModel):
    """API 展示的逐要求结论及双侧原文来源快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    fact_id: UUID
    requirement_text: str
    requirement_status: ComplianceRequirementStatus
    tender_source_refs: tuple[dict[str, object], ...]
    comparison_kind: ComplianceComparisonKind
    machine_decision: ComplianceDecision
    final_decision: ComplianceDecision
    decision_source: ComplianceReviewSource
    reason_code: str
    evidence: ComplianceEvidence | None = None
    rationale: str
    updated_at: datetime


class ComplianceProductView(BaseModel):
    """API 展示的候选产品结论；始终包含设备全部要求。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_id: UUID
    product_id: UUID
    product_name: str
    product_model: str | None = None
    status: ComplianceProductTaskStatus
    verdict: ProductComplianceVerdict
    version: int = Field(ge=1)
    requirements: tuple[ComplianceRequirementView, ...] = ()
    failure_stage: ComplianceFailureStage | None = None
    error_code: str | None = None


class ComplianceAnalysisView(BaseModel):
    """设备级匹配接口的完整当前视图。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    analysis: ComplianceAnalysis
    products: tuple[ComplianceProductView, ...] = ()


class ComplianceReviewRecord(BaseModel):
    """逐要求人工复核的不可变历史。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    task_version: int = Field(ge=1)
    decision: ComplianceDecision
    reason_code: str
    evidence: ComplianceEvidence | None = None
    created_at: datetime


class ComplianceRequirementRunRecord(BaseModel):
    """一条要求在一次不可变产品运行中的机器结果和动作链。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    run_number: int = Field(ge=1)
    input_fingerprint: str = Field(min_length=64, max_length=64)
    agent_model: str
    result: ComplianceRequirementResult
    steps: tuple[ComplianceAgentStep, ...]
    created_at: datetime


class ComplianceRequirementHistory(BaseModel):
    """逐要求的当前快照、机器运行与人工覆盖完整证据链。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    current: ComplianceRequirementView
    machine_runs: tuple[ComplianceRequirementRunRecord, ...]
    human_reviews: tuple[ComplianceReviewRecord, ...]


def aggregate_product_verdict(
    decisions: tuple[ComplianceDecision | str, ...],
) -> ProductComplianceVerdict:
    """全部满足才通过；任一明确不满足即失败；其余一律未知。"""
    normalized = tuple(ComplianceDecision(item) for item in decisions)
    if not normalized:
        return ProductComplianceVerdict.UNKNOWN
    if ComplianceDecision.NOT_SATISFIED in normalized:
        return ProductComplianceVerdict.FAIL
    if all(item is ComplianceDecision.SATISFIED for item in normalized):
        return ProductComplianceVerdict.PASS
    return ProductComplianceVerdict.UNKNOWN


def aggregate_device_verdict(
    verdicts: tuple[ProductComplianceVerdict | str, ...],
) -> DeviceComplianceVerdict:
    """任一产品完全满足则设备通过；全失败才失败，否则未知。"""
    normalized = tuple(ProductComplianceVerdict(item) for item in verdicts)
    if not normalized:
        return DeviceComplianceVerdict.UNKNOWN
    if ProductComplianceVerdict.PASS in normalized:
        return DeviceComplianceVerdict.PASS
    if all(item is ProductComplianceVerdict.FAIL for item in normalized):
        return DeviceComplianceVerdict.FAIL
    return DeviceComplianceVerdict.UNKNOWN


def build_compliance_input_fingerprint(payload: dict[str, object]) -> str:
    """为设备、类别和产品快照生成稳定摘要，阻止过期结果写回。"""
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
