from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.product_scope_output_schemas import ProductExtractionOutput
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.product_document_scope import (
    ProductIdentity,
    ProductScopeAnalysis,
    ProductScopeAnalysisStage,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.domain.product_model_scope import (
    ProductModelScopeAnalysisStatus,
    normalized_model_key,
)
from app.infrastructure.db.models.product_document_scope import (
    ProductScopeAnalysisModel,
    ProductScopeAnalysisStepModel,
    ProductScopeHumanReviewModel,
)
from app.infrastructure.db.models.product_model_scope import (
    ProductModelScopeAnalysisModel,
)
from app.shared.exceptions import PersistenceError, ProductScopeAnalysisConflictError


INITIAL_ANALYSIS_VERSION = 1
INITIAL_ATTEMPT_COUNT = 0
INITIAL_MODEL_SCOPE_VERSION = 1
INITIAL_MODEL_SCOPE_ATTEMPT_COUNT = 0
RECLAIMABLE_ANALYSIS_STATUSES = tuple(
    status.value
    for status in (
        ProductScopeAnalysisStatus.TITLE_ANALYZING,
        ProductScopeAnalysisStatus.PARSING,
        ProductScopeAnalysisStatus.FIRST_10_ANALYZING,
        ProductScopeAnalysisStatus.FIRST_20_ANALYZING,
    )
)


class SqlAlchemyProductScopeAnalysisRepository:
    """使用短事务、唯一约束和 Worker 租约持久化分析状态。"""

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

    async def create_or_get(self, document_id: UUID) -> ProductScopeAnalysis:
        timestamp = self._now()
        statement = (
            insert(ProductScopeAnalysisModel)
            .values(
                id=self._new_id(),
                document_id=document_id,
                status=ProductScopeAnalysisStatus.QUEUED.value,
                machine_decision=ProductScopeDecision.UNKNOWN.value,
                final_decision=ProductScopeDecision.UNKNOWN.value,
                products=[],
                version=INITIAL_ANALYSIS_VERSION,
                attempt_count=INITIAL_ATTEMPT_COUNT,
                created_at=timestamp,
                updated_at=timestamp,
            )
            .on_conflict_do_nothing(index_elements=["document_id"])
        )
        try:
            async with self._session.begin():
                await self._session.execute(statement)
                model = await self._session.scalar(
                    select(ProductScopeAnalysisModel).where(
                        ProductScopeAnalysisModel.document_id == document_id
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope analysis creation failed") from error
        if model is None:
            raise PersistenceError("Product scope analysis was not created")
        return self._to_domain(model)

    async def get_by_id(self, analysis_id: UUID) -> ProductScopeAnalysis | None:
        return await self._get_one(
            ProductScopeAnalysisModel.id == analysis_id
        )

    async def get_by_document_id(
        self, document_id: UUID
    ) -> ProductScopeAnalysis | None:
        return await self._get_one(
            ProductScopeAnalysisModel.document_id == document_id
        )

    async def set_status(
        self,
        analysis_id: UUID,
        status: ProductScopeAnalysisStatus,
    ) -> ProductScopeAnalysis:
        return await self._mutate(analysis_id, status=status.value, error_code=None)

    async def save_parse_artifacts(
        self,
        analysis_id: UUID,
        artifacts: ParsedDocumentArtifacts,
    ) -> ProductScopeAnalysis:
        return await self._mutate(
            analysis_id,
            page_count=artifacts.document_ir.page_count,
            middle_json_object_key=artifacts.middle_json_object_key,
            content_list_object_key=artifacts.content_list_object_key,
            document_ir_object_key=artifacts.document_ir_object_key,
        )

    async def record_step(
        self,
        analysis_id: UUID,
        stage: ProductScopeAnalysisStage,
        candidate_block_ids: list[str],
        output: ProductExtractionOutput,
    ) -> None:
        try:
            async with self._session.begin():
                current_attempt = await self._session.scalar(
                    select(func.max(ProductScopeAnalysisStepModel.attempt_number)).where(
                        ProductScopeAnalysisStepModel.analysis_id == analysis_id,
                        ProductScopeAnalysisStepModel.stage == stage.value,
                    )
                )
                self._session.add(
                    ProductScopeAnalysisStepModel(
                        id=self._new_id(),
                        analysis_id=analysis_id,
                        stage=stage.value,
                        attempt_number=(current_attempt or 0) + 1,
                        candidate_block_ids=candidate_block_ids,
                        decision=output.decision.value,
                        output_json=output.model_dump(mode="json"),
                        created_at=self._now(),
                    )
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope analysis step save failed") from error

    async def complete(
        self,
        analysis_id: UUID,
        stage: ProductScopeAnalysisStage,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis:
        timestamp = self._now()
        products = self._products_json(output)
        statement = (
            update(ProductScopeAnalysisModel)
            .where(ProductScopeAnalysisModel.id == analysis_id)
            .values(
                status=ProductScopeAnalysisStatus.COMPLETED.value,
                machine_decision=output.decision.value,
                final_decision=output.decision.value,
                products=products,
                source_stage=stage.value,
                lease_owner=None,
                lease_until=None,
                updated_at=timestamp,
                version=ProductScopeAnalysisModel.version + 1,
            )
            .returning(ProductScopeAnalysisModel)
        )
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
                if model is None:
                    raise PersistenceError("Product scope analysis does not exist")
                await self._enqueue_model_scope_if_multiple(
                    analysis_id=analysis_id,
                    output=output,
                    timestamp=timestamp,
                )
        except PersistenceError:
            raise
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope completion failed") from error
        return self._to_domain(model)

    async def require_human_review(
        self, analysis_id: UUID
    ) -> ProductScopeAnalysis:
        return await self._mutate(
            analysis_id,
            status=ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW.value,
            machine_decision=ProductScopeDecision.UNKNOWN.value,
            final_decision=ProductScopeDecision.UNKNOWN.value,
            products=[],
            lease_owner=None,
            lease_until=None,
        )

    async def save_human_review(
        self,
        analysis_id: UUID,
        expected_version: int,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis:
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductScopeAnalysisModel)
                    .where(ProductScopeAnalysisModel.id == analysis_id)
                    .with_for_update()
                )
                if model is None:
                    raise ProductScopeAnalysisConflictError("Analysis does not exist")
                if model.version != expected_version:
                    raise ProductScopeAnalysisConflictError("Analysis version is stale")
                if model.status != ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW.value:
                    raise ProductScopeAnalysisConflictError(
                        "Analysis no longer needs human review"
                    )
                products = self._products_json(output)
                self._session.add(
                    ProductScopeHumanReviewModel(
                        id=self._new_id(),
                        analysis_id=analysis_id,
                        decision=output.decision.value,
                        products=products,
                        created_at=self._now(),
                    )
                )
                model.status = ProductScopeAnalysisStatus.COMPLETED.value
                model.final_decision = output.decision.value
                model.products = products
                model.source_stage = ProductScopeAnalysisStage.HUMAN_REVIEW.value
                model.version += 1
                model.updated_at = self._now()
                await self._enqueue_model_scope_if_multiple(
                    analysis_id=analysis_id,
                    output=output,
                    timestamp=model.updated_at,
                )
                await self._session.flush()
        except ProductScopeAnalysisConflictError:
            raise
        except SQLAlchemyError as error:
            raise PersistenceError("Human review save failed") from error
        return self._to_domain(model)

    async def retry_failed(self, analysis_id: UUID) -> ProductScopeAnalysis:
        analysis = await self.get_by_id(analysis_id)
        if analysis is None or analysis.status is not ProductScopeAnalysisStatus.FAILED:
            raise ProductScopeAnalysisConflictError(
                "Only failed analysis can be retried"
            )
        return await self._mutate(
            analysis_id,
            status=ProductScopeAnalysisStatus.QUEUED.value,
            error_code=None,
            lease_owner=None,
            lease_until=None,
        )

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ProductScopeAnalysis | None:
        claim_time = self._now()
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductScopeAnalysisModel)
                    .where(
                        or_(
                            ProductScopeAnalysisModel.status
                            == ProductScopeAnalysisStatus.QUEUED.value,
                            and_(
                                ProductScopeAnalysisModel.status.in_(
                                    RECLAIMABLE_ANALYSIS_STATUSES
                                ),
                                ProductScopeAnalysisModel.lease_until.is_not(None),
                                ProductScopeAnalysisModel.lease_until < claim_time,
                            ),
                        )
                    )
                    .order_by(ProductScopeAnalysisModel.created_at)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if model is None:
                    return None
                model.status = ProductScopeAnalysisStatus.TITLE_ANALYZING.value
                model.lease_owner = worker_id
                model.lease_until = lease_until
                model.attempt_count += 1
                model.version += 1
                model.updated_at = self._now()
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope analysis claim failed") from error
        return self._to_domain(model)

    async def mark_failed(self, analysis_id: UUID, error_code: str) -> None:
        await self._mutate(
            analysis_id,
            status=ProductScopeAnalysisStatus.FAILED.value,
            error_code=error_code,
            lease_owner=None,
            lease_until=None,
        )

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        lease_until: datetime,
    ) -> bool:
        statement = (
            update(ProductScopeAnalysisModel)
            .where(
                ProductScopeAnalysisModel.id == analysis_id,
                ProductScopeAnalysisModel.lease_owner == worker_id,
                ProductScopeAnalysisModel.status.in_(RECLAIMABLE_ANALYSIS_STATUSES),
            )
            .values(lease_until=lease_until, updated_at=self._now())
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope analysis lease renewal failed") from error
        return result.rowcount == 1

    async def _get_one(self, condition: object) -> ProductScopeAnalysis | None:
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductScopeAnalysisModel).where(condition)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope analysis lookup failed") from error
        return self._to_domain(model) if model is not None else None

    async def _mutate(self, analysis_id: UUID, **values: object) -> ProductScopeAnalysis:
        values.update(
            updated_at=self._now(),
            version=ProductScopeAnalysisModel.version + 1,
        )
        statement = (
            update(ProductScopeAnalysisModel)
            .where(ProductScopeAnalysisModel.id == analysis_id)
            .values(**values)
            .returning(ProductScopeAnalysisModel)
        )
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Product scope analysis update failed") from error
        if model is None:
            raise PersistenceError("Product scope analysis does not exist")
        return self._to_domain(model)

    @staticmethod
    def _products_json(
        output: ProductExtractionOutput,
    ) -> list[dict[str, str | None]]:
        return [product.model_dump(mode="json") for product in output.products]

    async def _enqueue_model_scope_if_multiple(
        self,
        *,
        analysis_id: UUID,
        output: ProductExtractionOutput,
        timestamp: datetime,
    ) -> None:
        """在父结论事务内幂等创建后续任务，避免提交后遗漏任务。"""
        if output.decision is not ProductScopeDecision.MULTIPLE:
            return
        models: list[str] = []
        normalized: set[str] = set()
        for product in output.products:
            if product.model is None:
                raise ValueError("MULTIPLE output requires concrete model names")
            key = normalized_model_key(product.model)
            if key not in normalized:
                models.append(product.model)
                normalized.add(key)
        if len(models) < 2:
            raise ValueError("MULTIPLE output requires at least two distinct models")
        statement = (
            insert(ProductModelScopeAnalysisModel)
            .values(
                id=self._new_id(),
                product_scope_analysis_id=analysis_id,
                status=ProductModelScopeAnalysisStatus.QUEUED.value,
                models=models,
                version=INITIAL_MODEL_SCOPE_VERSION,
                attempt_count=INITIAL_MODEL_SCOPE_ATTEMPT_COUNT,
                created_at=timestamp,
                updated_at=timestamp,
            )
            .on_conflict_do_nothing(index_elements=["product_scope_analysis_id"])
        )
        await self._session.execute(statement)

    @staticmethod
    def _to_domain(model: ProductScopeAnalysisModel) -> ProductScopeAnalysis:
        return ProductScopeAnalysis(
            id=model.id,
            document_id=model.document_id,
            status=ProductScopeAnalysisStatus(model.status),
            machine_decision=ProductScopeDecision(model.machine_decision),
            final_decision=ProductScopeDecision(model.final_decision),
            products=tuple(ProductIdentity.model_validate(item) for item in model.products),
            source_stage=(
                ProductScopeAnalysisStage(model.source_stage)
                if model.source_stage is not None
                else None
            ),
            page_count=model.page_count,
            middle_json_object_key=model.middle_json_object_key,
            content_list_object_key=model.content_list_object_key,
            document_ir_object_key=model.document_ir_object_key,
            error_code=model.error_code,
            version=model.version,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )
