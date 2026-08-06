from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
    normalized_model_key,
)
from app.infrastructure.db.models.product_model_scope import (
    ProductModelScopeAnalysisModel,
)
from app.shared.exceptions import (
    PersistenceError,
    ProductModelScopeAnalysisConflictError,
)


INITIAL_MODEL_SCOPE_VERSION = 1
INITIAL_MODEL_SCOPE_ATTEMPT_COUNT = 0
MINIMUM_MODEL_SCOPE_MODELS = 2
RECLAIMABLE_MODEL_SCOPE_STATUSES = (
    ProductModelScopeAnalysisStatus.ANALYZING.value,
)


def canonical_model_snapshot(models: tuple[str, ...]) -> tuple[str, ...]:
    """保存去重后的首阶段型号文本，并保持首阶段输出顺序。"""
    result: list[str] = []
    keys: set[str] = set()
    for raw_model in models:
        model = raw_model.strip()
        key = normalized_model_key(model)
        if not key:
            raise ValueError("model scope task requires concrete models")
        if key not in keys:
            result.append(model)
            keys.add(key)
    if len(result) < MINIMUM_MODEL_SCOPE_MODELS:
        raise ValueError("model scope task requires multiple concrete models")
    return tuple(result)


class SqlAlchemyProductModelScopeAnalysisRepository:
    """使用唯一约束、短事务和租约持久化逐块型号范围任务。"""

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

    async def create_or_get(
        self,
        product_scope_analysis_id: UUID,
        models: tuple[str, ...],
    ) -> ProductModelScopeAnalysis:
        snapshot = canonical_model_snapshot(models)
        timestamp = self._now()
        statement = (
            insert(ProductModelScopeAnalysisModel)
            .values(
                id=self._new_id(),
                product_scope_analysis_id=product_scope_analysis_id,
                status=ProductModelScopeAnalysisStatus.QUEUED.value,
                models=list(snapshot),
                version=INITIAL_MODEL_SCOPE_VERSION,
                attempt_count=INITIAL_MODEL_SCOPE_ATTEMPT_COUNT,
                created_at=timestamp,
                updated_at=timestamp,
            )
            .on_conflict_do_nothing(index_elements=["product_scope_analysis_id"])
        )
        try:
            async with self._session.begin():
                await self._session.execute(statement)
                model = await self._session.scalar(
                    select(ProductModelScopeAnalysisModel).where(
                        ProductModelScopeAnalysisModel.product_scope_analysis_id
                        == product_scope_analysis_id
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product model scope creation failed") from error
        if model is None:
            raise PersistenceError("Product model scope analysis was not created")
        if tuple(model.models) != snapshot:
            raise ProductModelScopeAnalysisConflictError(
                "Existing model scope task has a different model snapshot"
            )
        return self._to_domain(model)

    async def get_by_id(
        self,
        analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None:
        return await self._get_one(ProductModelScopeAnalysisModel.id == analysis_id)

    async def get_by_product_scope_analysis_id(
        self,
        product_scope_analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None:
        return await self._get_one(
            ProductModelScopeAnalysisModel.product_scope_analysis_id
            == product_scope_analysis_id
        )

    async def complete(
        self,
        analysis_id: UUID,
        result_object_key: str,
    ) -> ProductModelScopeAnalysis:
        return await self._mutate_from_status(
            analysis_id,
            ProductModelScopeAnalysisStatus.ANALYZING,
            status=ProductModelScopeAnalysisStatus.COMPLETED.value,
            result_object_key=result_object_key,
            error_code=None,
            lease_owner=None,
            lease_until=None,
        )

    async def retry_failed(self, analysis_id: UUID) -> ProductModelScopeAnalysis:
        return await self._mutate_from_status(
            analysis_id,
            ProductModelScopeAnalysisStatus.FAILED,
            status=ProductModelScopeAnalysisStatus.QUEUED.value,
            error_code=None,
            result_object_key=None,
            lease_owner=None,
            lease_until=None,
        )

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ProductModelScopeAnalysis | None:
        claim_time = self._now()
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductModelScopeAnalysisModel)
                    .where(
                        or_(
                            ProductModelScopeAnalysisModel.status
                            == ProductModelScopeAnalysisStatus.QUEUED.value,
                            and_(
                                ProductModelScopeAnalysisModel.status.in_(
                                    RECLAIMABLE_MODEL_SCOPE_STATUSES
                                ),
                                ProductModelScopeAnalysisModel.lease_until.is_not(None),
                                ProductModelScopeAnalysisModel.lease_until < claim_time,
                            ),
                        )
                    )
                    .order_by(ProductModelScopeAnalysisModel.created_at)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if model is None:
                    return None
                model.status = ProductModelScopeAnalysisStatus.ANALYZING.value
                model.lease_owner = worker_id
                model.lease_until = lease_until
                model.attempt_count += 1
                model.version += 1
                model.updated_at = self._now()
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product model scope claim failed") from error
        return self._to_domain(model)

    async def mark_failed(self, analysis_id: UUID, error_code: str) -> None:
        statement = (
            update(ProductModelScopeAnalysisModel)
            .where(ProductModelScopeAnalysisModel.id == analysis_id)
            .values(
                status=ProductModelScopeAnalysisStatus.FAILED.value,
                error_code=error_code,
                lease_owner=None,
                lease_until=None,
                updated_at=self._now(),
                version=ProductModelScopeAnalysisModel.version + 1,
            )
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Product model scope failure save failed") from error
        if result.rowcount != 1:
            raise PersistenceError("Product model scope analysis does not exist")

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        lease_until: datetime,
    ) -> bool:
        statement = (
            update(ProductModelScopeAnalysisModel)
            .where(
                ProductModelScopeAnalysisModel.id == analysis_id,
                ProductModelScopeAnalysisModel.lease_owner == worker_id,
                ProductModelScopeAnalysisModel.status
                == ProductModelScopeAnalysisStatus.ANALYZING.value,
            )
            .values(lease_until=lease_until, updated_at=self._now())
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Product model scope lease renewal failed") from error
        return result.rowcount == 1

    async def _get_one(self, condition: object) -> ProductModelScopeAnalysis | None:
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductModelScopeAnalysisModel).where(condition)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product model scope lookup failed") from error
        return self._to_domain(model) if model is not None else None

    async def _mutate_from_status(
        self,
        analysis_id: UUID,
        expected_status: ProductModelScopeAnalysisStatus,
        **values: object,
    ) -> ProductModelScopeAnalysis:
        values.update(
            updated_at=self._now(),
            version=ProductModelScopeAnalysisModel.version + 1,
        )
        statement = (
            update(ProductModelScopeAnalysisModel)
            .where(
                ProductModelScopeAnalysisModel.id == analysis_id,
                ProductModelScopeAnalysisModel.status == expected_status.value,
            )
            .values(**values)
            .returning(ProductModelScopeAnalysisModel)
        )
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Product model scope update failed") from error
        if model is None:
            raise ProductModelScopeAnalysisConflictError(
                f"Model scope task must be {expected_status.value}"
            )
        return self._to_domain(model)

    @staticmethod
    def _to_domain(model: ProductModelScopeAnalysisModel) -> ProductModelScopeAnalysis:
        return ProductModelScopeAnalysis(
            id=model.id,
            product_scope_analysis_id=model.product_scope_analysis_id,
            status=ProductModelScopeAnalysisStatus(model.status),
            models=tuple(model.models),
            result_object_key=model.result_object_key,
            error_code=model.error_code,
            version=model.version,
            attempt_count=model.attempt_count,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )
