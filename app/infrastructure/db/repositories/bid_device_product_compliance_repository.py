from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, or_, select, update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.ports.bid_device_product_compliance_repository import (
    ClaimedProductComplianceWorkItem,
)
from app.domain.bid_device_product_compliance import (
    ComplianceAnalysis,
    ComplianceAnalysisStatus,
    ComplianceAnalysisView,
    ComplianceComparisonKind,
    ComplianceDecision,
    ComplianceEvidence,
    ComplianceFailureStage,
    ComplianceProductTaskStatus,
    ComplianceProductView,
    ComplianceRequirement,
    ComplianceRequirementResult,
    ComplianceRequirementHistory,
    ComplianceRequirementRunRecord,
    ComplianceRequirementStatus,
    ComplianceRequirementView,
    ComplianceReviewRecord,
    ComplianceReviewSource,
    DeviceComplianceVerdict,
    ProductComplianceEvaluation,
    ProductComplianceVerdict,
    ProductEvidenceSnippet,
    aggregate_device_verdict,
    aggregate_product_verdict,
    build_compliance_input_fingerprint,
)
from app.domain.product import ProductFactStatus, ProductStatus
from app.infrastructure.db.models.bid_device_category_classification import (
    BidDeviceCategoryClassificationAnalysisModel,
)
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
    TenderDeviceFactModel,
    TenderDeviceModel,
)
from app.infrastructure.db.models.bid_device_product_compliance import (
    COMPLIANCE_ERROR_MAX_LENGTH,
    BidDeviceProductComplianceAnalysisModel,
    BidDeviceProductComplianceReviewModel,
    BidDeviceProductComplianceRunModel,
    BidDeviceProductComplianceStepModel,
    BidDeviceProductRequirementResultModel,
    BidDeviceProductTaskModel,
)
from app.infrastructure.db.models.product import (
    ProductModel,
    ProductSemanticTextModel,
    ProductSpecificationModel,
)
from app.shared.constants import EMBEDDING_LEASE_OWNER_MAX_LENGTH
from app.shared.exceptions import (
    BidDeviceProductComplianceConflictError,
    InvalidBidDeviceProductComplianceError,
)


async def mark_product_compliance_stale_for_device_locked(
    session: AsyncSession,
    device_id: UUID,
    timestamp: datetime,
) -> int:
    """上游设备事实或最终类别变化时，撤销旧任务并失效当前结论。"""
    analysis_ids = tuple(
        (
            await session.scalars(
                select(BidDeviceProductComplianceAnalysisModel.id)
                .where(
                    BidDeviceProductComplianceAnalysisModel.device_id == device_id,
                    BidDeviceProductComplianceAnalysisModel.status
                    != ComplianceAnalysisStatus.STALE.value,
                )
                .with_for_update()
            )
        ).all()
    )
    return await _mark_product_compliance_stale_locked(
        session,
        analysis_ids,
        timestamp,
    )


async def _mark_product_compliance_stale_locked(
    session: AsyncSession,
    analysis_ids: tuple[UUID, ...],
    timestamp: datetime,
) -> int:
    """在已锁定父分析后，先撤销子任务，再发布 ``STALE`` 状态。"""
    if not analysis_ids:
        return 0
    # generation 是 worker 回写令牌。即使远程调用已经发出，旧 worker 返回后也会
    # 因 generation、active、status 或租约任一条件不符而拒绝写入。
    await session.execute(
        sql_update(BidDeviceProductTaskModel)
        .where(
            BidDeviceProductTaskModel.analysis_id.in_(analysis_ids),
            BidDeviceProductTaskModel.active.is_(True),
        )
        .values(
            active=False,
            status=ComplianceProductTaskStatus.COMPLETED.value,
            verdict=ProductComplianceVerdict.UNKNOWN.value,
            version=BidDeviceProductTaskModel.version + 1,
            generation=BidDeviceProductTaskModel.generation + 1,
            lease_owner=None,
            lease_until=None,
            failure_stage=None,
            error_code=None,
            updated_at=timestamp,
        )
    )
    result = await session.execute(
        sql_update(BidDeviceProductComplianceAnalysisModel)
        .where(
            BidDeviceProductComplianceAnalysisModel.id.in_(analysis_ids),
        )
        .values(
            status=ComplianceAnalysisStatus.STALE.value,
            verdict=DeviceComplianceVerdict.UNKNOWN.value,
            passing_product_ids=[],
            failure_stage=None,
            error_code=None,
            version=BidDeviceProductComplianceAnalysisModel.version + 1,
            generation=BidDeviceProductComplianceAnalysisModel.generation + 1,
            updated_at=timestamp,
        )
    )
    return result.rowcount


async def mark_product_compliance_stale_for_categories_locked(
    session: AsyncSession,
    category_ids: set[UUID],
    timestamp: datetime,
) -> int:
    """产品归类或知识变化时，失效对应类别下所有设备匹配。"""
    if not category_ids:
        return 0
    analysis_ids = tuple(
        (
            await session.scalars(
                select(BidDeviceProductComplianceAnalysisModel.id)
                .where(
                    BidDeviceProductComplianceAnalysisModel.category_id.in_(category_ids),
                    BidDeviceProductComplianceAnalysisModel.status
                    != ComplianceAnalysisStatus.STALE.value,
                )
                .with_for_update()
            )
        ).all()
    )
    return await _mark_product_compliance_stale_locked(
        session,
        analysis_ids,
        timestamp,
    )


async def mark_all_product_compliance_stale_locked(
    session: AsyncSession,
    timestamp: datetime,
) -> int:
    """类别体系整体失效时撤销全部产品匹配当前结论。"""
    analysis_ids = tuple(
        (
            await session.scalars(
                select(BidDeviceProductComplianceAnalysisModel.id)
                .where(
                    BidDeviceProductComplianceAnalysisModel.status
                    != ComplianceAnalysisStatus.STALE.value
                )
                .with_for_update()
            )
        ).all()
    )
    return await _mark_product_compliance_stale_locked(
        session,
        analysis_ids,
        timestamp,
    )


class SqlAlchemyBidDeviceProductComplianceRepository:
    """以显式启动、产品级租约和输入摘要保护匹配结果。"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        now: Callable[[], datetime] | None = None,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._session = session
        self._now = now or (lambda: datetime.now(UTC))
        self._new_id = new_id

    async def start(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> ComplianceAnalysisView:
        timestamp = self._now()
        async with self._session.begin():
            device = await self._session.scalar(
                select(TenderDeviceModel)
                .join(
                    BidDeviceLibraryExtractionModel,
                    BidDeviceLibraryExtractionModel.id == TenderDeviceModel.extraction_id,
                )
                .where(
                    TenderDeviceModel.id == device_id,
                    BidDeviceLibraryExtractionModel.document_id == document_id,
                )
            )
            if device is None:
                raise InvalidBidDeviceProductComplianceError(
                    "device does not exist in the bid document"
                )
            category = await self._session.scalar(
                select(BidDeviceCategoryClassificationAnalysisModel).where(
                    BidDeviceCategoryClassificationAnalysisModel.device_id == device_id,
                    BidDeviceCategoryClassificationAnalysisModel.final_decision == "CATEGORY",
                    BidDeviceCategoryClassificationAnalysisModel.final_category_id.is_not(None),
                )
            )
            if category is None or category.final_category_id is None:
                raise InvalidBidDeviceProductComplianceError(
                    "device category must be finalized before product compliance starts"
                )
            facts = tuple(
                (
                    await self._session.scalars(
                        select(TenderDeviceFactModel)
                        .where(TenderDeviceFactModel.device_id == device_id)
                        .order_by(TenderDeviceFactModel.sequence_no)
                    )
                ).all()
            )
            if not facts:
                raise InvalidBidDeviceProductComplianceError(
                    "device compliance requires at least one atomic requirement"
                )
            products = tuple(
                (
                    await self._session.scalars(
                        select(ProductModel)
                        .where(
                            ProductModel.category_id == category.final_category_id,
                            ProductModel.status == ProductStatus.DONE.value,
                        )
                        .order_by(ProductModel.name, ProductModel.id)
                    )
                ).all()
            )
            device_fingerprint = build_compliance_input_fingerprint(
                {
                    "device_id": device_id,
                    "name": device.name,
                    "facts": [
                        {
                            "id": item.id,
                            "kind": item.kind,
                            "key": item.key_text,
                            "value": item.value_text,
                            "statement": item.statement_text,
                            "status": item.fact_status,
                            "source_refs": item.source_refs,
                        }
                        for item in facts
                    ],
                }
            )
            product_fingerprint = build_compliance_input_fingerprint(
                {
                    "category_id": category.final_category_id,
                    "products": [
                        {
                            "id": item.id,
                            "source_hash": item.source_hash,
                            "updated_at": item.updated_at,
                        }
                        for item in products
                    ],
                }
            )
            analysis = await self._session.scalar(
                select(BidDeviceProductComplianceAnalysisModel)
                .where(BidDeviceProductComplianceAnalysisModel.device_id == device_id)
                .with_for_update()
            )
            if analysis is not None and analysis.status != ComplianceAnalysisStatus.STALE.value:
                # POST 在相同当前输入上幂等，避免刷新页面重复触发全部 LLM 成本。
                pass
            elif analysis is None:
                analysis = BidDeviceProductComplianceAnalysisModel(
                    id=self._new_id(),
                    document_id=document_id,
                    device_id=device_id,
                    category_id=category.final_category_id,
                    status=(
                        ComplianceAnalysisStatus.QUEUED.value
                        if products
                        else ComplianceAnalysisStatus.COMPLETED.value
                    ),
                    verdict=DeviceComplianceVerdict.UNKNOWN.value,
                    passing_product_ids=[],
                    device_input_fingerprint=device_fingerprint,
                    product_scope_fingerprint=product_fingerprint,
                    version=1,
                    generation=1,
                    failure_stage=None,
                    error_code=None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                self._session.add(analysis)
                await self._session.flush()
                for product in products:
                    self._session.add(
                        self._new_product_task(analysis.id, product.id, timestamp)
                    )
            else:
                analysis.category_id = category.final_category_id
                analysis.status = (
                    ComplianceAnalysisStatus.QUEUED.value
                    if products
                    else ComplianceAnalysisStatus.COMPLETED.value
                )
                analysis.verdict = DeviceComplianceVerdict.UNKNOWN.value
                analysis.passing_product_ids = []
                analysis.device_input_fingerprint = device_fingerprint
                analysis.product_scope_fingerprint = product_fingerprint
                analysis.version += 1
                analysis.generation += 1
                analysis.failure_stage = None
                analysis.error_code = None
                analysis.updated_at = timestamp
                existing = {
                    item.product_id: item
                    for item in (
                        await self._session.scalars(
                            select(BidDeviceProductTaskModel)
                            .where(BidDeviceProductTaskModel.analysis_id == analysis.id)
                            .with_for_update()
                        )
                    ).all()
                }
                # 先撤销上一批候选；运行/步骤/人工历史保留在同一任务下，
                # 但领取、展示和聚合只读取本轮重新激活的产品。
                for previous_task in existing.values():
                    previous_task.active = False
                    previous_task.status = ComplianceProductTaskStatus.COMPLETED.value
                    previous_task.verdict = ProductComplianceVerdict.UNKNOWN.value
                    previous_task.version += 1
                    previous_task.lease_owner = None
                    previous_task.lease_until = None
                    previous_task.failure_stage = None
                    previous_task.error_code = None
                    previous_task.updated_at = timestamp
                for product in products:
                    task = existing.get(product.id)
                    if task is None:
                        self._session.add(
                            self._new_product_task(analysis.id, product.id, timestamp)
                        )
                    else:
                        task.active = True
                        task.status = ComplianceProductTaskStatus.QUEUED.value
                        task.verdict = ProductComplianceVerdict.UNKNOWN.value
                        task.version += 1
                        task.generation += 1
                        task.lease_owner = None
                        task.lease_until = None
                        task.failure_stage = None
                        task.error_code = None
                        task.updated_at = timestamp
            await self._session.flush()
        view = await self.get(document_id, device_id)
        if view is None:  # pragma: no cover - the transaction just created the row
            raise RuntimeError("compliance analysis disappeared after start")
        return view

    async def get(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> ComplianceAnalysisView | None:
        analysis = await self._session.scalar(
            select(BidDeviceProductComplianceAnalysisModel).where(
                BidDeviceProductComplianceAnalysisModel.document_id == document_id,
                BidDeviceProductComplianceAnalysisModel.device_id == device_id,
            )
        )
        if analysis is None:
            return None
        return await self._build_analysis_view(analysis)

    async def get_product(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
    ) -> ComplianceProductView | None:
        analysis = await self._session.scalar(
            select(BidDeviceProductComplianceAnalysisModel).where(
                BidDeviceProductComplianceAnalysisModel.document_id == document_id,
                BidDeviceProductComplianceAnalysisModel.device_id == device_id,
            )
        )
        if analysis is None:
            return None
        task = await self._session.scalar(
            select(BidDeviceProductTaskModel).where(
                BidDeviceProductTaskModel.analysis_id == analysis.id,
                BidDeviceProductTaskModel.product_id == product_id,
                BidDeviceProductTaskModel.active.is_(True),
            )
        )
        return None if task is None else await self._build_product_view(task)

    async def list_requirement_history(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
        fact_id: UUID,
    ) -> ComplianceRequirementHistory | None:
        product = await self.get_product(document_id, device_id, product_id)
        if product is None:
            return None
        current = next(
            (item for item in product.requirements if item.fact_id == fact_id),
            None,
        )
        if current is None:
            return None
        result = await self._session.scalar(
            select(BidDeviceProductRequirementResultModel).where(
                BidDeviceProductRequirementResultModel.task_id == product.task_id,
                BidDeviceProductRequirementResultModel.fact_id == fact_id,
            )
        )
        if result is None:
            return None
        runs = tuple(
            (
                await self._session.scalars(
                    select(BidDeviceProductComplianceRunModel)
                    .where(BidDeviceProductComplianceRunModel.task_id == product.task_id)
                    .order_by(BidDeviceProductComplianceRunModel.run_number)
                )
            ).all()
        )
        machine_runs: list[ComplianceRequirementRunRecord] = []
        for run in runs:
            evaluation = ProductComplianceEvaluation.model_validate(run.run_data)
            machine_result = next(
                (
                    item
                    for item in evaluation.requirement_results
                    if item.fact_id == fact_id
                ),
                None,
            )
            if machine_result is None:
                continue
            machine_runs.append(
                ComplianceRequirementRunRecord(
                    run_id=run.id,
                    run_number=run.run_number,
                    input_fingerprint=run.input_fingerprint,
                    agent_model=run.agent_model,
                    result=machine_result,
                    steps=tuple(
                        item
                        for item in evaluation.steps
                        if item.requirement_fact_id == fact_id
                    ),
                    created_at=run.created_at,
                )
            )
        reviews = tuple(
            (
                await self._session.scalars(
                    select(BidDeviceProductComplianceReviewModel)
                    .where(BidDeviceProductComplianceReviewModel.result_id == result.id)
                    .order_by(BidDeviceProductComplianceReviewModel.created_at)
                )
            ).all()
        )
        return ComplianceRequirementHistory(
            current=current,
            machine_runs=tuple(machine_runs),
            human_reviews=tuple(
                ComplianceReviewRecord(
                    id=item.id,
                    task_version=item.task_version,
                    decision=ComplianceDecision(item.decision),
                    reason_code=item.reason_code,
                    evidence=(
                        ComplianceEvidence.model_validate(item.evidence)
                        if item.evidence is not None
                        else None
                    ),
                    created_at=item.created_at,
                )
                for item in reviews
            )
        )

    async def save_human_review(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
        fact_id: UUID,
        *,
        expected_task_version: int,
        decision: ComplianceDecision,
        reason_code: str,
        product_source_ids: tuple[UUID, ...],
        product_quote: str | None,
    ) -> ComplianceAnalysisView:
        timestamp = self._now()
        async with self._session.begin():
            analysis = await self._session.scalar(
                select(BidDeviceProductComplianceAnalysisModel)
                .where(
                    BidDeviceProductComplianceAnalysisModel.document_id == document_id,
                    BidDeviceProductComplianceAnalysisModel.device_id == device_id,
                )
                .with_for_update()
            )
            if analysis is None:
                raise InvalidBidDeviceProductComplianceError("compliance analysis does not exist")
            task = await self._session.scalar(
                select(BidDeviceProductTaskModel)
                .where(
                    BidDeviceProductTaskModel.analysis_id == analysis.id,
                    BidDeviceProductTaskModel.product_id == product_id,
                )
                .with_for_update()
            )
            if task is None:
                raise InvalidBidDeviceProductComplianceError("product is not a current candidate")
            if task.version != expected_task_version:
                raise BidDeviceProductComplianceConflictError("product task version has changed")
            result = await self._session.scalar(
                select(BidDeviceProductRequirementResultModel)
                .where(
                    BidDeviceProductRequirementResultModel.task_id == task.id,
                    BidDeviceProductRequirementResultModel.fact_id == fact_id,
                )
                .with_for_update()
            )
            if result is None:
                raise InvalidBidDeviceProductComplianceError("requirement result does not exist")
            evidence = await self._build_human_evidence(
                product_id,
                fact_id,
                decision=decision,
                product_source_ids=product_source_ids,
                product_quote=product_quote,
            )
            reason = reason_code.strip()
            if not reason:
                raise InvalidBidDeviceProductComplianceError("review reason must not be blank")
            review = BidDeviceProductComplianceReviewModel(
                id=self._new_id(),
                result_id=result.id,
                source_run_id=result.source_run_id,
                task_version=task.version,
                decision=decision.value,
                reason_code=reason,
                evidence=evidence.model_dump(mode="json") if evidence else None,
                created_at=timestamp,
            )
            self._session.add(review)
            result.final_decision = decision.value
            result.decision_source = ComplianceReviewSource.HUMAN.value
            result.reason_code = reason
            result.evidence = evidence.model_dump(mode="json") if evidence else None
            result.updated_at = timestamp
            task.version += 1
            await self._recompute_task(task, timestamp)
            await self._recompute_analysis(analysis, timestamp)
        view = await self.get(document_id, device_id)
        if view is None:  # pragma: no cover
            raise RuntimeError("compliance analysis disappeared after review")
        return view

    async def retry_failed(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> ComplianceAnalysisView | None:
        timestamp = self._now()
        async with self._session.begin():
            analysis = await self._session.scalar(
                select(BidDeviceProductComplianceAnalysisModel)
                .where(
                    BidDeviceProductComplianceAnalysisModel.document_id == document_id,
                    BidDeviceProductComplianceAnalysisModel.device_id == device_id,
                )
                .with_for_update()
            )
            if analysis is None:
                return None
            tasks = tuple(
                (
                    await self._session.scalars(
                        select(BidDeviceProductTaskModel)
                        .where(
                            BidDeviceProductTaskModel.analysis_id == analysis.id,
                            BidDeviceProductTaskModel.active.is_(True),
                            BidDeviceProductTaskModel.status
                            == ComplianceProductTaskStatus.FAILED.value,
                        )
                        .with_for_update()
                    )
                ).all()
            )
            if not tasks:
                raise BidDeviceProductComplianceConflictError("no failed product task to retry")
            for task in tasks:
                task.status = ComplianceProductTaskStatus.QUEUED.value
                task.verdict = ProductComplianceVerdict.UNKNOWN.value
                task.version += 1
                task.generation += 1
                task.failure_stage = None
                task.error_code = None
                task.lease_owner = None
                task.lease_until = None
                task.updated_at = timestamp
            analysis.status = ComplianceAnalysisStatus.QUEUED.value
            analysis.verdict = DeviceComplianceVerdict.UNKNOWN.value
            analysis.passing_product_ids = []
            analysis.version += 1
            analysis.failure_stage = None
            analysis.error_code = None
            analysis.updated_at = timestamp
        return await self.get(document_id, device_id)

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ClaimedProductComplianceWorkItem | None:
        worker = worker_id.strip()
        timestamp = self._now()
        if (
            not worker
            or len(worker) > EMBEDDING_LEASE_OWNER_MAX_LENGTH
            or lease_until <= timestamp
        ):
            raise ValueError("product compliance lease is invalid")
        async with self._session.begin():
            task = await self._session.scalar(
                select(BidDeviceProductTaskModel)
                .where(
                    BidDeviceProductTaskModel.active.is_(True),
                    or_(
                        BidDeviceProductTaskModel.status == ComplianceProductTaskStatus.QUEUED.value,
                        and_(
                            BidDeviceProductTaskModel.status == ComplianceProductTaskStatus.RUNNING.value,
                            BidDeviceProductTaskModel.lease_until < timestamp,
                        ),
                    )
                )
                .order_by(BidDeviceProductTaskModel.updated_at, BidDeviceProductTaskModel.id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if task is None:
                return None
            analysis = await self._session.get(BidDeviceProductComplianceAnalysisModel, task.analysis_id)
            product = await self._session.get(ProductModel, task.product_id)
            if analysis is None or product is None:
                raise BidDeviceProductComplianceConflictError("product task snapshot is incomplete")
            facts = tuple(
                (
                    await self._session.scalars(
                        select(TenderDeviceFactModel)
                        .where(TenderDeviceFactModel.device_id == analysis.device_id)
                        .order_by(TenderDeviceFactModel.sequence_no)
                    )
                ).all()
            )
            specifications = tuple(
                (
                    await self._session.scalars(
                        select(ProductSpecificationModel)
                        .where(
                            ProductSpecificationModel.product_id == product.id,
                            ProductSpecificationModel.fact_status
                            == ProductFactStatus.CONFIRMED.value,
                        )
                        .order_by(ProductSpecificationModel.spec_name, ProductSpecificationModel.id)
                    )
                ).all()
            )
            semantics = tuple(
                (
                    await self._session.scalars(
                        select(ProductSemanticTextModel)
                        .where(ProductSemanticTextModel.product_id == product.id)
                        .order_by(ProductSemanticTextModel.sequence_no)
                    )
                ).all()
            )
            input_fingerprint = build_compliance_input_fingerprint(
                {
                    "analysis_generation": analysis.generation,
                    "device": analysis.device_input_fingerprint,
                    "product_id": product.id,
                    "product_source_hash": product.source_hash,
                    "specifications": [
                        {"id": item.id, "updated_at": item.updated_at}
                        for item in specifications
                    ],
                    "semantics": [
                        {
                            "id": item.id,
                            "source_hash": item.source_hash,
                            "generation": item.embedding_generation,
                        }
                        for item in semantics
                    ],
                }
            )
            task.status = ComplianceProductTaskStatus.RUNNING.value
            task.attempt_count += 1
            task.lease_owner = worker
            task.lease_until = lease_until
            task.updated_at = timestamp
            analysis.status = ComplianceAnalysisStatus.RUNNING.value
            analysis.updated_at = timestamp
            return ClaimedProductComplianceWorkItem(
                task_id=task.id,
                analysis_id=analysis.id,
                generation=task.generation,
                input_fingerprint=input_fingerprint,
                product_id=product.id,
                product_name=product.name,
                requirements=tuple(
                    ComplianceRequirement(
                        fact_id=item.id,
                        text=(
                            f"{item.key_text}：{item.value_text}"
                            if item.kind == "KEY_VALUE"
                            else item.statement_text or ""
                        ),
                        status=ComplianceRequirementStatus(item.fact_status),
                    )
                    for item in facts
                ),
                initial_evidence=tuple(
                    ProductEvidenceSnippet(
                        source_id=item.id,
                        text=f"{item.spec_name}：{item.value_text or item.value_json}",
                        source_pointer=f"product-specifications/{item.id}",
                    )
                    for item in specifications
                ),
            )

    async def save_evaluation(
        self,
        work_item: ClaimedProductComplianceWorkItem,
        worker_id: str,
        evaluation: ProductComplianceEvaluation,
    ) -> None:
        timestamp = self._now()
        async with self._session.begin():
            task, analysis = await self._locked_owned_task(work_item, worker_id)
            run = BidDeviceProductComplianceRunModel(
                id=self._new_id(),
                task_id=task.id,
                run_number=task.run_count + 1,
                input_fingerprint=work_item.input_fingerprint,
                agent_model=evaluation.agent_model,
                verdict=evaluation.verdict.value,
                run_data=evaluation.model_dump(mode="json"),
                created_at=timestamp,
            )
            self._session.add(run)
            await self._session.flush()
            for item in evaluation.requirement_results:
                current = await self._session.scalar(
                    select(BidDeviceProductRequirementResultModel)
                    .where(
                        BidDeviceProductRequirementResultModel.task_id == task.id,
                        BidDeviceProductRequirementResultModel.fact_id == item.fact_id,
                    )
                    .with_for_update()
                )
                values = {
                    "source_run_id": run.id,
                    "comparison_kind": item.comparison_kind.value,
                    "machine_decision": item.machine_decision.value,
                    "final_decision": item.final_decision.value,
                    "decision_source": item.decision_source.value,
                    "reason_code": item.reason_code,
                    "evidence": item.evidence.model_dump(mode="json") if item.evidence else None,
                    "rationale": item.rationale,
                    "updated_at": timestamp,
                }
                if current is None:
                    self._session.add(
                        BidDeviceProductRequirementResultModel(
                            id=self._new_id(),
                            task_id=task.id,
                            fact_id=item.fact_id,
                            created_at=timestamp,
                            **values,
                        )
                    )
                else:
                    for key, value in values.items():
                        setattr(current, key, value)
            for step in evaluation.steps:
                self._session.add(
                    BidDeviceProductComplianceStepModel(
                        id=self._new_id(),
                        run_id=run.id,
                        fact_id=step.requirement_fact_id,
                        sequence_no=step.sequence_no,
                        action=step.action.value,
                        rationale=step.rationale,
                        observation_code=step.observation_code,
                        created_at=timestamp,
                    )
                )
            task.run_count += 1
            task.version += 1
            task.verdict = evaluation.verdict.value
            task.status = (
                ComplianceProductTaskStatus.NEEDS_HUMAN_REVIEW.value
                if evaluation.verdict is ProductComplianceVerdict.UNKNOWN
                else ComplianceProductTaskStatus.COMPLETED.value
            )
            task.lease_owner = None
            task.lease_until = None
            task.failure_stage = None
            task.error_code = None
            task.updated_at = timestamp
            await self._recompute_analysis(analysis, timestamp)

    async def mark_failed(
        self,
        work_item: ClaimedProductComplianceWorkItem,
        worker_id: str,
        *,
        stage: ComplianceFailureStage,
        error_code: str,
    ) -> None:
        timestamp = self._now()
        async with self._session.begin():
            task, analysis = await self._locked_owned_task(work_item, worker_id)
            task.status = ComplianceProductTaskStatus.FAILED.value
            task.verdict = ProductComplianceVerdict.UNKNOWN.value
            task.version += 1
            task.lease_owner = None
            task.lease_until = None
            task.failure_stage = stage.value
            task.error_code = error_code[:COMPLIANCE_ERROR_MAX_LENGTH]
            task.updated_at = timestamp
            await self._recompute_analysis(analysis, timestamp)

    async def renew_lease(
        self,
        task_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool:
        result = await self._session.execute(
            sql_update(BidDeviceProductTaskModel)
            .where(
                BidDeviceProductTaskModel.id == task_id,
                BidDeviceProductTaskModel.status == ComplianceProductTaskStatus.RUNNING.value,
                BidDeviceProductTaskModel.lease_owner == worker_id,
                BidDeviceProductTaskModel.generation == generation,
            )
            .values(lease_until=lease_until, updated_at=self._now())
        )
        await self._session.commit()
        return result.rowcount == 1

    async def _locked_owned_task(
        self,
        work_item: ClaimedProductComplianceWorkItem,
        worker_id: str,
    ) -> tuple[
        BidDeviceProductTaskModel,
        BidDeviceProductComplianceAnalysisModel,
    ]:
        # 全部涉及父子状态的写操作统一按“分析 -> 产品任务”顺序加锁，
        # 避免上游失效、人工复核和 worker 回写互相形成锁顺序反转。
        analysis = await self._session.scalar(
            select(BidDeviceProductComplianceAnalysisModel)
            .where(BidDeviceProductComplianceAnalysisModel.id == work_item.analysis_id)
            .with_for_update()
        )
        if (
            analysis is None
            or analysis.status == ComplianceAnalysisStatus.STALE.value
        ):
            raise BidDeviceProductComplianceConflictError("product compliance analysis is stale")
        task = await self._session.scalar(
            select(BidDeviceProductTaskModel)
            .where(
                BidDeviceProductTaskModel.id == work_item.task_id,
                BidDeviceProductTaskModel.analysis_id == analysis.id,
            )
            .with_for_update()
        )
        if (
            task is None
            or not task.active
            or task.status != ComplianceProductTaskStatus.RUNNING.value
            or task.lease_owner != worker_id
            or task.generation != work_item.generation
        ):
            raise BidDeviceProductComplianceConflictError("product compliance lease was lost")
        return task, analysis

    async def _build_human_evidence(
        self,
        product_id: UUID,
        fact_id: UUID,
        *,
        decision: ComplianceDecision,
        product_source_ids: tuple[UUID, ...],
        product_quote: str | None,
    ) -> ComplianceEvidence | None:
        if decision is ComplianceDecision.UNKNOWN:
            if product_source_ids or product_quote is not None:
                raise InvalidBidDeviceProductComplianceError(
                    "unknown review must not attach conclusive evidence"
                )
            return None
        quote = (product_quote or "").strip()
        if not product_source_ids or not quote:
            raise InvalidBidDeviceProductComplianceError(
                "conclusive review requires product sources and a quote"
            )
        specifications = tuple(
            (
                await self._session.scalars(
                    select(ProductSpecificationModel).where(
                        ProductSpecificationModel.product_id == product_id,
                        ProductSpecificationModel.id.in_(product_source_ids),
                    )
                )
            ).all()
        )
        semantics = tuple(
            (
                await self._session.scalars(
                    select(ProductSemanticTextModel).where(
                        ProductSemanticTextModel.product_id == product_id,
                        ProductSemanticTextModel.id.in_(product_source_ids),
                    )
                )
            ).all()
        )
        found_ids = {item.id for item in specifications} | {item.id for item in semantics}
        texts = [
            f"{item.spec_name}：{item.value_text or item.value_json}"
            for item in specifications
        ] + [item.semantic_text for item in semantics]
        if found_ids != set(product_source_ids) or not any(quote in text for text in texts):
            raise InvalidBidDeviceProductComplianceError(
                "review evidence is outside the current product source whitelist"
            )
        return ComplianceEvidence(
            tender_fact_id=fact_id,
            product_source_ids=product_source_ids,
            product_quote=quote,
        )

    async def _recompute_task(
        self,
        task: BidDeviceProductTaskModel,
        timestamp: datetime,
    ) -> None:
        decisions = tuple(
            (
                await self._session.scalars(
                    select(BidDeviceProductRequirementResultModel.final_decision).where(
                        BidDeviceProductRequirementResultModel.task_id == task.id
                    )
                )
            ).all()
        )
        verdict = aggregate_product_verdict(decisions)
        task.verdict = verdict.value
        task.status = (
            ComplianceProductTaskStatus.NEEDS_HUMAN_REVIEW.value
            if verdict is ProductComplianceVerdict.UNKNOWN
            else ComplianceProductTaskStatus.COMPLETED.value
        )
        task.updated_at = timestamp

    async def _recompute_analysis(
        self,
        analysis: BidDeviceProductComplianceAnalysisModel,
        timestamp: datetime,
    ) -> None:
        tasks = tuple(
            (
                await self._session.scalars(
                    select(BidDeviceProductTaskModel).where(
                        BidDeviceProductTaskModel.analysis_id == analysis.id,
                        BidDeviceProductTaskModel.active.is_(True),
                    )
                )
            ).all()
        )
        verdict = aggregate_device_verdict(tuple(item.verdict for item in tasks))
        statuses = {item.status for item in tasks}
        if ComplianceProductTaskStatus.FAILED.value in statuses:
            failed = next(item for item in tasks if item.status == ComplianceProductTaskStatus.FAILED.value)
            analysis.status = ComplianceAnalysisStatus.FAILED.value
            analysis.failure_stage = failed.failure_stage or ComplianceFailureStage.PERSISTENCE.value
            analysis.error_code = failed.error_code or "PRODUCT_TASK_FAILED"
        elif statuses & {
            ComplianceProductTaskStatus.QUEUED.value,
            ComplianceProductTaskStatus.RUNNING.value,
        }:
            analysis.status = (
                ComplianceAnalysisStatus.RUNNING.value
                if ComplianceProductTaskStatus.RUNNING.value in statuses
                else ComplianceAnalysisStatus.QUEUED.value
            )
            analysis.failure_stage = None
            analysis.error_code = None
        elif ComplianceProductTaskStatus.NEEDS_HUMAN_REVIEW.value in statuses:
            analysis.status = ComplianceAnalysisStatus.NEEDS_HUMAN_REVIEW.value
            analysis.failure_stage = None
            analysis.error_code = None
        else:
            analysis.status = ComplianceAnalysisStatus.COMPLETED.value
            analysis.failure_stage = None
            analysis.error_code = None
        analysis.verdict = verdict.value
        analysis.passing_product_ids = [
            str(item.product_id)
            for item in tasks
            if item.verdict == ProductComplianceVerdict.PASS.value
        ]
        analysis.version += 1
        analysis.updated_at = timestamp

    def _new_product_task(
        self,
        analysis_id: UUID,
        product_id: UUID,
        timestamp: datetime,
    ) -> BidDeviceProductTaskModel:
        return BidDeviceProductTaskModel(
            id=self._new_id(),
            analysis_id=analysis_id,
            product_id=product_id,
            active=True,
            status=ComplianceProductTaskStatus.QUEUED.value,
            verdict=ProductComplianceVerdict.UNKNOWN.value,
            version=1,
            generation=1,
            run_count=0,
            attempt_count=0,
            lease_owner=None,
            lease_until=None,
            failure_stage=None,
            error_code=None,
            created_at=timestamp,
            updated_at=timestamp,
        )

    async def _build_analysis_view(
        self,
        model: BidDeviceProductComplianceAnalysisModel,
    ) -> ComplianceAnalysisView:
        tasks = tuple(
            (
                await self._session.scalars(
                    select(BidDeviceProductTaskModel)
                    .where(
                        BidDeviceProductTaskModel.analysis_id == model.id,
                        BidDeviceProductTaskModel.active.is_(True),
                    )
                    .order_by(BidDeviceProductTaskModel.created_at, BidDeviceProductTaskModel.id)
                )
            ).all()
        )
        return ComplianceAnalysisView(
            analysis=ComplianceAnalysis(
                id=model.id,
                document_id=model.document_id,
                device_id=model.device_id,
                category_id=model.category_id,
                status=ComplianceAnalysisStatus(model.status),
                verdict=DeviceComplianceVerdict(model.verdict),
                passing_product_ids=tuple(UUID(item) for item in model.passing_product_ids),
                device_input_fingerprint=model.device_input_fingerprint,
                product_scope_fingerprint=model.product_scope_fingerprint,
                version=model.version,
                created_at=model.created_at,
                updated_at=model.updated_at,
            ),
            products=tuple([await self._build_product_view(item) for item in tasks]),
        )

    async def _build_product_view(
        self,
        task: BidDeviceProductTaskModel,
    ) -> ComplianceProductView:
        product = await self._session.get(ProductModel, task.product_id)
        results = tuple(
            (
                await self._session.scalars(
                    select(BidDeviceProductRequirementResultModel)
                    .where(BidDeviceProductRequirementResultModel.task_id == task.id)
                    .order_by(BidDeviceProductRequirementResultModel.created_at)
                )
            ).all()
        )
        facts = {
            item.id: item
            for item in (
                await self._session.scalars(
                    select(TenderDeviceFactModel).where(
                        TenderDeviceFactModel.id.in_([item.fact_id for item in results])
                    )
                )
            ).all()
        } if results else {}
        return ComplianceProductView(
            task_id=task.id,
            product_id=task.product_id,
            product_name=product.name if product is not None else "已删除产品",
            product_model=product.model if product is not None else None,
            status=ComplianceProductTaskStatus(task.status),
            verdict=ProductComplianceVerdict(task.verdict),
            version=task.version,
            requirements=tuple(
                self._requirement_view(item, facts[item.fact_id])
                for item in results
                if item.fact_id in facts
            ),
            failure_stage=(
                ComplianceFailureStage(task.failure_stage)
                if task.failure_stage is not None
                else None
            ),
            error_code=task.error_code,
        )

    @staticmethod
    def _requirement_view(
        result: BidDeviceProductRequirementResultModel,
        fact: TenderDeviceFactModel,
    ) -> ComplianceRequirementView:
        requirement_text = (
            f"{fact.key_text}：{fact.value_text}"
            if fact.kind == "KEY_VALUE"
            else fact.statement_text or ""
        )
        return ComplianceRequirementView(
            id=result.id,
            fact_id=result.fact_id,
            requirement_text=requirement_text,
            requirement_status=ComplianceRequirementStatus(fact.fact_status),
            tender_source_refs=tuple(fact.source_refs),
            comparison_kind=ComplianceComparisonKind(result.comparison_kind),
            machine_decision=ComplianceDecision(result.machine_decision),
            final_decision=ComplianceDecision(result.final_decision),
            decision_source=ComplianceReviewSource(result.decision_source),
            reason_code=result.reason_code,
            evidence=(
                ComplianceEvidence.model_validate(result.evidence)
                if result.evidence is not None
                else None
            ),
            rationale=result.rationale,
            updated_at=result.updated_at,
        )
