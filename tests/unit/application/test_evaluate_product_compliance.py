from __future__ import annotations

from collections import deque
from decimal import Decimal
from uuid import UUID

import pytest

from app.agents.bid_device_product_compliance_output_schemas import (
    ComplianceAgentTurn,
)
from app.application.evaluate_bid_device_product_compliance import (
    EvaluateProductComplianceHandler,
    ProductComplianceWorkItem,
)
from app.domain.bid_device_product_compliance import (
    ComplianceAgentAction,
    ComplianceDecision,
    ComplianceRequirement,
    ComplianceRequirementStatus,
    ProductEvidenceSnippet,
)


PRODUCT_ID = UUID("00000000-0000-0000-0000-000000000001")
FACT_ID = UUID("00000000-0000-0000-0000-000000000002")
SOURCE_ID = UUID("00000000-0000-0000-0000-000000000003")
OTHER_SOURCE_ID = UUID("00000000-0000-0000-0000-000000000004")


class StubAgent:
    model_name = "stub-agent"

    def __init__(self, turns: tuple[ComplianceAgentTurn, ...]) -> None:
        self.turns = deque(turns)
        self.calls = 0

    async def next_action(self, context):
        self.calls += 1
        return self.turns.popleft()


class StubRetriever:
    def __init__(self, evidence: tuple[ProductEvidenceSnippet, ...]) -> None:
        self.evidence = evidence
        self.queries: list[str] = []

    async def search(self, *, product_id: UUID, query: str):
        assert product_id == PRODUCT_ID
        self.queries.append(query)
        return self.evidence


class StubUnitConverter:
    def __init__(self) -> None:
        self.calls: list[tuple[Decimal, str, str]] = []

    async def convert(self, *, value: Decimal, from_unit: str, to_unit: str):
        self.calls.append((value, from_unit, to_unit))
        if (from_unit, to_unit) == ("g", "kg"):
            return value / Decimal("1000")
        raise ValueError("incompatible units")


def _work_item(requirement_text: str = "载重量不低于 10 kg") -> ProductComplianceWorkItem:
    return ProductComplianceWorkItem(
        product_id=PRODUCT_ID,
        product_name="测试产品",
        requirements=(
            ComplianceRequirement(fact_id=FACT_ID, text=requirement_text),
        ),
        initial_evidence=(),
    )


@pytest.mark.asyncio
async def test_agent_searches_converts_compares_and_finishes_when_ready() -> None:
    snippet = ProductEvidenceSnippet(
        source_id=SOURCE_ID,
        text="额定载重量为 12000 g",
        source_pointer="products/1/specifications/1",
    )
    agent = StubAgent(
        (
            ComplianceAgentTurn(
                action=ComplianceAgentAction.SEARCH_PRODUCT_EVIDENCE,
                search_query="额定载重量",
                rationale="需要找到产品载重量证据",
            ),
            ComplianceAgentTurn(
                action=ComplianceAgentAction.COMPARE_NUMERIC,
                requirement_operator=">=",
                requirement_value=Decimal("10"),
                requirement_unit="kg",
                product_lower=Decimal("12000"),
                product_upper=Decimal("12000"),
                product_unit="g",
                product_source_ids=(SOURCE_ID,),
                product_quote="额定载重量为 12000 g",
                rationale="数值和单位明确，可以调用比较工具",
            ),
            ComplianceAgentTurn(
                action=ComplianceAgentAction.FINISH,
                decision=ComplianceDecision.SATISFIED,
                product_source_ids=(SOURCE_ID,),
                product_quote="额定载重量为 12000 g",
                reason_code="NUMERIC_CONSTRAINT_SATISFIED",
                rationale="工具已经得出满足结论",
            ),
        )
    )
    retriever = StubRetriever((snippet,))
    converter = StubUnitConverter()

    result = await EvaluateProductComplianceHandler(
        agent=agent,
        retriever=retriever,
        unit_converter=converter,
    ).handle(_work_item())

    assert result.verdict.value == "PASS"
    assert result.requirement_results[0].final_decision is ComplianceDecision.SATISFIED
    assert retriever.queries == ["额定载重量"]
    assert converter.calls == [
        (Decimal("12000"), "g", "kg"),
        (Decimal("12000"), "g", "kg"),
    ]
    assert tuple(step.action for step in result.steps) == (
        ComplianceAgentAction.SEARCH_PRODUCT_EVIDENCE,
        ComplianceAgentAction.COMPARE_NUMERIC,
        ComplianceAgentAction.FINISH,
    )


@pytest.mark.asyncio
async def test_agent_cannot_finish_conclusively_with_unlisted_product_source() -> None:
    agent = StubAgent(
        (
            ComplianceAgentTurn(
                action=ComplianceAgentAction.FINISH,
                decision=ComplianceDecision.SATISFIED,
                product_source_ids=(OTHER_SOURCE_ID,),
                product_quote="声称满足",
                reason_code="EXPLICIT_SUPPORT",
                rationale="引用了并不存在的来源",
            ),
        )
    )

    result = await EvaluateProductComplianceHandler(
        agent=agent,
        retriever=StubRetriever(()),
        unit_converter=StubUnitConverter(),
    ).handle(_work_item("支持远程控制"))

    requirement = result.requirement_results[0]
    assert requirement.final_decision is ComplianceDecision.UNKNOWN
    assert requirement.reason_code == "EVIDENCE_OUTSIDE_WHITELIST"
    assert requirement.evidence is None


@pytest.mark.asyncio
async def test_agent_step_limit_yields_unknown_instead_of_guessing() -> None:
    agent = StubAgent(
        tuple(
            ComplianceAgentTurn(
                action=ComplianceAgentAction.SEARCH_PRODUCT_EVIDENCE,
                search_query=query,
                rationale="继续检索",
            )
            for query in ("远程控制", "通讯方式", "网络接口")
        )
    )

    result = await EvaluateProductComplianceHandler(
        agent=agent,
        retriever=StubRetriever(()),
        unit_converter=StubUnitConverter(),
        max_steps=3,
        max_searches=2,
    ).handle(_work_item("支持远程控制"))

    requirement = result.requirement_results[0]
    assert requirement.final_decision is ComplianceDecision.UNKNOWN
    assert requirement.reason_code == "SEARCH_LIMIT_REACHED"
    assert agent.calls == 3


@pytest.mark.asyncio
async def test_all_requirements_are_evaluated_even_after_explicit_failure() -> None:
    evidence = (
        ProductEvidenceSnippet(
            source_id=SOURCE_ID,
            text="仅支持本地控制",
            source_pointer="products/1/specifications/1",
        ),
    )
    agent = StubAgent(
        (
            ComplianceAgentTurn(
                action=ComplianceAgentAction.COMPARE_NON_NUMERIC,
                decision=ComplianceDecision.NOT_SATISFIED,
                product_source_ids=(SOURCE_ID,),
                product_quote="仅支持本地控制",
                reason_code="EXPLICIT_CONTRADICTION",
                rationale="产品证据与要求直接冲突",
            ),
            ComplianceAgentTurn(
                action=ComplianceAgentAction.FINISH,
                decision=ComplianceDecision.NOT_SATISFIED,
                product_source_ids=(SOURCE_ID,),
                product_quote="仅支持本地控制",
                reason_code="EXPLICIT_CONTRADICTION",
                rationale="已有明确比较结果",
            ),
            ComplianceAgentTurn(
                action=ComplianceAgentAction.FINISH,
                decision=ComplianceDecision.UNKNOWN,
                reason_code="NO_EXPLICIT_EVIDENCE",
                rationale="产品资料没有明确说明",
            ),
        )
    )
    work_item = ProductComplianceWorkItem(
        product_id=PRODUCT_ID,
        product_name="测试产品",
        requirements=(
            ComplianceRequirement(fact_id=FACT_ID, text="必须支持远程控制"),
            ComplianceRequirement(
                fact_id=UUID("00000000-0000-0000-0000-000000000005"),
                text="必须支持自动校准",
            ),
        ),
        initial_evidence=evidence,
    )

    result = await EvaluateProductComplianceHandler(
        agent=agent,
        retriever=StubRetriever(evidence),
        unit_converter=StubUnitConverter(),
    ).handle(work_item)

    assert len(result.requirement_results) == 2
    assert result.verdict.value == "FAIL"


@pytest.mark.asyncio
async def test_conflicting_tender_requirement_stays_unknown_without_agent_guess() -> None:
    agent = StubAgent(())
    work_item = ProductComplianceWorkItem(
        product_id=PRODUCT_ID,
        product_name="测试产品",
        requirements=(
            ComplianceRequirement(
                fact_id=FACT_ID,
                text="载重量：10 kg / 20 kg",
                status=ComplianceRequirementStatus.CONFLICT,
            ),
        ),
        initial_evidence=(),
    )

    result = await EvaluateProductComplianceHandler(
        agent=agent,
        retriever=StubRetriever(()),
        unit_converter=StubUnitConverter(),
    ).handle(work_item)

    assert result.requirement_results[0].final_decision is ComplianceDecision.UNKNOWN
    assert result.requirement_results[0].reason_code == "TENDER_REQUIREMENT_CONFLICT"
    assert agent.calls == 0
