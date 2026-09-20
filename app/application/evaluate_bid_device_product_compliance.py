from __future__ import annotations

from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents.bid_device_product_compliance_output_schemas import ComplianceAgentTurn
from app.application.ports.bid_device_product_compliance_agent import (
    BidDeviceProductComplianceAgent,
)
from app.application.ports.compliance_product_evidence_retriever import (
    ComplianceProductEvidenceRetriever,
)
from app.application.ports.unit_converter import UnitConverter
from app.business.product_matching.numeric_comparator import (
    NumericConstraint,
    NumericInterval,
    compare_numeric_requirement,
)
from app.domain.bid_device_product_compliance import (
    ComplianceAgentAction,
    ComplianceAgentStep,
    ComplianceComparisonKind,
    ComplianceDecision,
    ComplianceEvidence,
    ComplianceRequirement,
    ComplianceRequirementResult,
    ComplianceRequirementStatus,
    ProductComplianceEvaluation,
    ProductEvidenceSnippet,
    aggregate_product_verdict,
)


DEFAULT_COMPLIANCE_AGENT_MAX_STEPS = 8
DEFAULT_COMPLIANCE_AGENT_MAX_SEARCHES = 2
COMPLIANCE_OBSERVATION_SEARCHED = "PRODUCT_EVIDENCE_SEARCHED"
COMPLIANCE_OBSERVATION_COMPARED = "COMPARISON_COMPLETED"
COMPLIANCE_REASON_STEP_LIMIT = "STEP_LIMIT_REACHED"
COMPLIANCE_REASON_SEARCH_LIMIT = "SEARCH_LIMIT_REACHED"
COMPLIANCE_REASON_DUPLICATE_SEARCH = "DUPLICATE_SEARCH"
COMPLIANCE_REASON_INVALID_EVIDENCE = "EVIDENCE_OUTSIDE_WHITELIST"
COMPLIANCE_REASON_INVALID_FINISH = "FINISH_NOT_SUPPORTED_BY_COMPARISON"
COMPLIANCE_REASON_UNIT_INCOMPATIBLE = "INCOMPATIBLE_UNITS"


class ProductComplianceWorkItem(BaseModel):
    """一个产品任务使用的设备要求和产品证据初始白名单。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID
    product_name: str = Field(min_length=1)
    requirements: tuple[ComplianceRequirement, ...] = Field(min_length=1)
    initial_evidence: tuple[ProductEvidenceSnippet, ...] = ()

    @model_validator(mode="after")
    def require_distinct_inputs(self) -> Self:
        if len({item.fact_id for item in self.requirements}) != len(self.requirements):
            raise ValueError("product compliance requirements must be distinct")
        if len({item.source_id for item in self.initial_evidence}) != len(
            self.initial_evidence
        ):
            raise ValueError("initial product evidence must be distinct")
        return self


class ComplianceToolObservation(BaseModel):
    """控制器交还给 Agent 的可信工具观察。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: ComplianceAgentAction
    code: str
    decision: ComplianceDecision | None = None
    evidence: ComplianceEvidence | None = None


class ComplianceAgentContext(BaseModel):
    """每轮只提供当前要求、白名单证据和之前的可信观察。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID
    product_name: str
    requirement: ComplianceRequirement
    available_evidence: tuple[ProductEvidenceSnippet, ...]
    observations: tuple[ComplianceToolObservation, ...]
    step_number: int = Field(ge=1)
    remaining_searches: int = Field(ge=0)


class EvaluateProductComplianceHandler:
    """受控运行 Agent，直到它结束或程序预算强制收敛为未知。"""

    def __init__(
        self,
        *,
        agent: BidDeviceProductComplianceAgent,
        retriever: ComplianceProductEvidenceRetriever,
        unit_converter: UnitConverter,
        max_steps: int = DEFAULT_COMPLIANCE_AGENT_MAX_STEPS,
        max_searches: int = DEFAULT_COMPLIANCE_AGENT_MAX_SEARCHES,
    ) -> None:
        if max_steps <= 0 or max_searches < 0:
            raise ValueError("compliance agent budgets are invalid")
        self._agent = agent
        self._retriever = retriever
        self._unit_converter = unit_converter
        self._max_steps = max_steps
        self._max_searches = max_searches

    async def handle(
        self,
        work_item: ProductComplianceWorkItem,
    ) -> ProductComplianceEvaluation:
        results: list[ComplianceRequirementResult] = []
        steps: list[ComplianceAgentStep] = []
        for requirement in work_item.requirements:
            if requirement.status is ComplianceRequirementStatus.CONFLICT:
                results.append(
                    self._unknown(
                        requirement,
                        "TENDER_REQUIREMENT_CONFLICT",
                        "招标设备事实存在冲突，必须先由人工确认要求本身",
                    )
                )
                continue
            result, requirement_steps = await self._evaluate_requirement(
                work_item,
                requirement,
            )
            results.append(result)
            steps.extend(requirement_steps)
        verdict = aggregate_product_verdict(
            tuple(item.final_decision for item in results)
        )
        return ProductComplianceEvaluation(
            product_id=work_item.product_id,
            verdict=verdict,
            requirement_results=tuple(results),
            steps=tuple(steps),
            agent_model=self._agent.model_name,
        )

    async def _evaluate_requirement(
        self,
        work_item: ProductComplianceWorkItem,
        requirement: ComplianceRequirement,
    ) -> tuple[ComplianceRequirementResult, tuple[ComplianceAgentStep, ...]]:
        evidence_by_id = {
            item.source_id: item for item in work_item.initial_evidence
        }
        observations: list[ComplianceToolObservation] = []
        steps: list[ComplianceAgentStep] = []
        searches: set[str] = set()
        last_comparison: ComplianceToolObservation | None = None

        for step_number in range(1, self._max_steps + 1):
            turn = await self._agent.next_action(
                ComplianceAgentContext(
                    product_id=work_item.product_id,
                    product_name=work_item.product_name,
                    requirement=requirement,
                    available_evidence=tuple(evidence_by_id.values()),
                    observations=tuple(observations),
                    step_number=step_number,
                    remaining_searches=max(self._max_searches - len(searches), 0),
                )
            )
            if turn.action is ComplianceAgentAction.SEARCH_PRODUCT_EVIDENCE:
                query = (turn.search_query or "").strip()
                if len(searches) >= self._max_searches:
                    steps.append(self._step(requirement, step_number, turn, COMPLIANCE_REASON_SEARCH_LIMIT))
                    return self._unknown(requirement, COMPLIANCE_REASON_SEARCH_LIMIT, turn.rationale), tuple(steps)
                if query in searches:
                    steps.append(self._step(requirement, step_number, turn, COMPLIANCE_REASON_DUPLICATE_SEARCH))
                    return self._unknown(requirement, COMPLIANCE_REASON_DUPLICATE_SEARCH, turn.rationale), tuple(steps)
                searches.add(query)
                found = await self._retriever.search(
                    product_id=work_item.product_id,
                    query=query,
                )
                for item in found:
                    evidence_by_id[item.source_id] = item
                observation = ComplianceToolObservation(
                    action=turn.action,
                    code=COMPLIANCE_OBSERVATION_SEARCHED,
                )
                observations.append(observation)
                steps.append(self._step(requirement, step_number, turn, observation.code))
                continue

            if turn.action is ComplianceAgentAction.COMPARE_NUMERIC:
                evidence = self._validated_evidence(
                    requirement,
                    turn,
                    evidence_by_id,
                )
                if evidence is None:
                    steps.append(self._step(requirement, step_number, turn, COMPLIANCE_REASON_INVALID_EVIDENCE))
                    return self._unknown(requirement, COMPLIANCE_REASON_INVALID_EVIDENCE, turn.rationale), tuple(steps)
                comparison = await self._compare_numeric(turn)
                last_comparison = ComplianceToolObservation(
                    action=turn.action,
                    code=comparison[1],
                    decision=comparison[0],
                    evidence=evidence if comparison[0] is not ComplianceDecision.UNKNOWN else None,
                )
                observations.append(last_comparison)
                steps.append(self._step(requirement, step_number, turn, last_comparison.code))
                continue

            if turn.action is ComplianceAgentAction.COMPARE_NON_NUMERIC:
                evidence = self._validated_evidence(
                    requirement,
                    turn,
                    evidence_by_id,
                )
                if turn.decision is not ComplianceDecision.UNKNOWN and evidence is None:
                    code = COMPLIANCE_REASON_INVALID_EVIDENCE
                    steps.append(self._step(requirement, step_number, turn, code))
                    return self._unknown(requirement, code, turn.rationale), tuple(steps)
                last_comparison = ComplianceToolObservation(
                    action=turn.action,
                    code=turn.reason_code or COMPLIANCE_OBSERVATION_COMPARED,
                    decision=turn.decision,
                    evidence=evidence,
                )
                observations.append(last_comparison)
                steps.append(self._step(requirement, step_number, turn, last_comparison.code))
                continue

            result = self._finish(
                requirement,
                turn,
                evidence_by_id,
                last_comparison,
            )
            steps.append(self._step(requirement, step_number, turn, result.reason_code))
            return result, tuple(steps)

        rationale = "Agent reached the configured step budget before a valid finish action"
        return self._unknown(requirement, COMPLIANCE_REASON_STEP_LIMIT, rationale), tuple(steps)

    async def _compare_numeric(
        self,
        turn: ComplianceAgentTurn,
    ) -> tuple[ComplianceDecision, str]:
        assert turn.requirement_operator is not None
        assert turn.requirement_unit is not None
        assert turn.product_lower is not None
        assert turn.product_upper is not None
        assert turn.product_unit is not None
        requirement = NumericConstraint(
            operator=turn.requirement_operator,  # type: ignore[arg-type]
            value=turn.requirement_value,
            lower=turn.requirement_lower,
            upper=turn.requirement_upper,
            unit=turn.requirement_unit,
        )
        product_lower = turn.product_lower
        product_upper = turn.product_upper
        product_unit = turn.product_unit.strip().casefold()
        if product_unit != requirement.unit:
            try:
                product_lower = await self._unit_converter.convert(
                    value=product_lower,
                    from_unit=product_unit,
                    to_unit=requirement.unit,
                )
                product_upper = await self._unit_converter.convert(
                    value=product_upper,
                    from_unit=product_unit,
                    to_unit=requirement.unit,
                )
                product_unit = requirement.unit
            except ValueError:
                return ComplianceDecision.UNKNOWN, COMPLIANCE_REASON_UNIT_INCOMPATIBLE
        result = compare_numeric_requirement(
            requirement,
            NumericInterval(
                lower=product_lower,
                upper=product_upper,
                unit=product_unit,
            ),
        )
        return result.decision, result.reason_code

    @staticmethod
    def _validated_evidence(
        requirement: ComplianceRequirement,
        turn: ComplianceAgentTurn,
        evidence_by_id: dict[UUID, ProductEvidenceSnippet],
    ) -> ComplianceEvidence | None:
        if not turn.product_source_ids or not turn.product_quote:
            return None
        selected = [evidence_by_id.get(item) for item in turn.product_source_ids]
        if any(item is None for item in selected):
            return None
        quote = turn.product_quote.strip()
        if not any(quote in item.text for item in selected if item is not None):
            return None
        return ComplianceEvidence(
            tender_fact_id=requirement.fact_id,
            product_source_ids=turn.product_source_ids,
            product_quote=quote,
        )

    def _finish(
        self,
        requirement: ComplianceRequirement,
        turn: ComplianceAgentTurn,
        evidence_by_id: dict[UUID, ProductEvidenceSnippet],
        last_comparison: ComplianceToolObservation | None,
    ) -> ComplianceRequirementResult:
        assert turn.decision is not None and turn.reason_code is not None
        if turn.decision is ComplianceDecision.UNKNOWN:
            return self._unknown(requirement, turn.reason_code, turn.rationale)
        evidence = self._validated_evidence(requirement, turn, evidence_by_id)
        if evidence is None:
            return self._unknown(
                requirement,
                COMPLIANCE_REASON_INVALID_EVIDENCE,
                turn.rationale,
            )
        if (
            last_comparison is None
            or last_comparison.decision is not turn.decision
            or last_comparison.evidence != evidence
        ):
            return self._unknown(
                requirement,
                COMPLIANCE_REASON_INVALID_FINISH,
                turn.rationale,
            )
        return ComplianceRequirementResult(
            fact_id=requirement.fact_id,
            comparison_kind=(
                ComplianceComparisonKind.NUMERIC
                if last_comparison.action is ComplianceAgentAction.COMPARE_NUMERIC
                else ComplianceComparisonKind.NON_NUMERIC
            ),
            machine_decision=turn.decision,
            final_decision=turn.decision,
            reason_code=last_comparison.code,
            evidence=evidence,
            rationale=turn.rationale,
        )

    @staticmethod
    def _unknown(
        requirement: ComplianceRequirement,
        reason_code: str,
        rationale: str,
    ) -> ComplianceRequirementResult:
        return ComplianceRequirementResult(
            fact_id=requirement.fact_id,
            comparison_kind=ComplianceComparisonKind.NON_NUMERIC,
            machine_decision=ComplianceDecision.UNKNOWN,
            final_decision=ComplianceDecision.UNKNOWN,
            reason_code=reason_code,
            evidence=None,
            rationale=rationale,
        )

    @staticmethod
    def _step(
        requirement: ComplianceRequirement,
        sequence_no: int,
        turn: ComplianceAgentTurn,
        observation_code: str,
    ) -> ComplianceAgentStep:
        return ComplianceAgentStep(
            requirement_fact_id=requirement.fact_id,
            sequence_no=sequence_no,
            action=turn.action,
            rationale=turn.rationale,
            observation_code=observation_code,
        )
