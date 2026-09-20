from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update as sql_update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.category_profile import (
    BoundaryStatus,
    CategoryBoundary,
    CategoryEmbeddingStatus,
    CategoryStatus,
    CategoryVectorType,
    build_category_vector_es_document_id,
)
from app.domain.product import (
    Product,
    ProductEmbeddingStatus,
    ProductSemanticText,
    ProductSourceReference,
)
from app.domain.product_category_classification import (
    CLASSIFICATION_CATEGORY_NAMES,
    CategoryScore,
    CategoryScoringDecision,
    CategoryScoringRoute,
    ClassificationCategoryVectorReference,
    ProductCategoryClassificationAnalysis,
    ProductCategoryClassificationRun,
    ProductCategoryClassificationStatus,
    ProductCategoryClassificationWorkItem,
    ProductCategoryDecision,
    ProductCategoryDecisionSource,
    ProductCategoryFailureStage,
    ProductCategoryHumanReview,
    ProductCategoryHumanReviewReason,
    ProductCategoryMachineRunData,
    ProductCategoryProjectionStatus,
    ProductCategoryProjectionWorkItem,
    ProductCategoryProjectionWorkItem,
    ProductCategoryRagEvidence,
    build_category_taxonomy_fingerprint,
    build_product_classification_profile_fingerprint,
)
from app.domain.product_profile import (
    ProductProfile,
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
    ProductProfileFeature,
    ProductProfileRetrievalEvidence,
    ProductProfileStatus,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryBoundaryModel,
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)
from app.infrastructure.db.models.product import ProductModel, ProductSemanticTextModel
from app.infrastructure.db.models.product_category_classification import (
    CLASSIFICATION_ERROR_CODE_MAX_LENGTH,
    ProductCategoryClassificationAnalysisModel,
    ProductCategoryClassificationRunModel,
    ProductCategoryHumanReviewModel,
)
from app.infrastructure.db.models.product_profile import (
    ProductProfileEmbeddingModel,
    ProductProfileFeatureModel,
    ProductProfileModel,
)
from app.infrastructure.db.repositories.bid_device_product_compliance_repository import (
    mark_product_compliance_stale_for_categories_locked,
)
from app.shared.constants import EMBEDDING_LEASE_OWNER_MAX_LENGTH
from app.shared.exceptions import (
    InvalidProductCategoryReviewError,
    PersistenceError,
    ProductCategoryClassificationConflictError,
)


CLASSIFICATION_HISTORY_MAX_LIMIT = 100


async def ensure_product_category_analysis_locked(
    session: AsyncSession,
    product_id: UUID,
    timestamp: datetime,
    *,
    new_id: Callable[[], UUID] = uuid4,
) -> ProductCategoryClassificationAnalysisModel:
    """调用方事务内为 Product 幂等补建唯一分类任务。"""
    model = await session.scalar(
        select(ProductCategoryClassificationAnalysisModel)
        .where(ProductCategoryClassificationAnalysisModel.product_id == product_id)
        .with_for_update()
    )
    if model is not None:
        return model
    model = ProductCategoryClassificationAnalysisModel(
        id=new_id(),
        product_id=product_id,
        status=ProductCategoryClassificationStatus.QUEUED.value,
        machine_decision=ProductCategoryDecision.UNKNOWN.value,
        machine_category_id=None,
        final_decision=ProductCategoryDecision.UNKNOWN.value,
        final_category_id=None,
        decision_source=None,
        review_reason=None,
        failure_stage=None,
        error_code=None,
        version=1,
        run_count=0,
        attempt_count=0,
        lease_owner=None,
        lease_until=None,
        projection_status=ProductCategoryProjectionStatus.DONE.value,
        created_at=timestamp,
        updated_at=timestamp,
    )
    session.add(model)
    await session.flush()
    return model


async def invalidate_product_category_analysis_locked(
    session: AsyncSession,
    product_id: UUID,
    timestamp: datetime,
    *,
    new_id: Callable[[], UUID] = uuid4,
) -> ProductCategoryClassificationAnalysisModel:
    """保留历史运行，撤销当前类别并把当前任务恢复为待处理。"""
    analysis = await ensure_product_category_analysis_locked(
        session, product_id, timestamp, new_id=new_id
    )
    product = await session.scalar(
        select(ProductModel).where(ProductModel.id == product_id).with_for_update()
    )
    if product is None:
        raise ProductCategoryClassificationConflictError("Product does not exist")
    await mark_product_compliance_stale_for_categories_locked(
        session,
        {product.category_id} if product.category_id is not None else set(),
        timestamp,
    )
    product.category_id = None
    product.category_level = None
    product.updated_at = timestamp
    analysis.status = ProductCategoryClassificationStatus.QUEUED.value
    analysis.machine_decision = ProductCategoryDecision.UNKNOWN.value
    analysis.machine_category_id = None
    analysis.final_decision = ProductCategoryDecision.UNKNOWN.value
    analysis.final_category_id = None
    analysis.decision_source = None
    analysis.review_reason = None
    analysis.failure_stage = None
    analysis.error_code = None
    analysis.version += 1
    analysis.lease_owner = None
    analysis.lease_until = None
    analysis.projection_status = ProductCategoryProjectionStatus.NOT_DONE.value
    analysis.updated_at = timestamp
    await session.flush()
    return analysis


async def invalidate_all_product_category_analyses_locked(
    session: AsyncSession,
    timestamp: datetime,
) -> int:
    """七类任一画像变化时撤销全部当前结论，机器及人工历史均保留。"""
    product_ids = tuple(
        (
            await session.scalars(
                select(ProductCategoryClassificationAnalysisModel.product_id)
            )
        ).all()
    )
    if not product_ids:
        return 0
    await session.execute(
        sql_update(ProductModel)
        .where(ProductModel.id.in_(product_ids))
        .values(category_id=None, category_level=None, updated_at=timestamp)
    )
    result = await session.execute(
        sql_update(ProductCategoryClassificationAnalysisModel)
        .where(ProductCategoryClassificationAnalysisModel.product_id.in_(product_ids))
        .values(
            status=ProductCategoryClassificationStatus.QUEUED.value,
            machine_decision=ProductCategoryDecision.UNKNOWN.value,
            machine_category_id=None,
            final_decision=ProductCategoryDecision.UNKNOWN.value,
            final_category_id=None,
            decision_source=None,
            review_reason=None,
            failure_stage=None,
            error_code=None,
            version=ProductCategoryClassificationAnalysisModel.version + 1,
            lease_owner=None,
            lease_until=None,
            projection_status=ProductCategoryProjectionStatus.NOT_DONE.value,
            updated_at=timestamp,
        )
    )
    return result.rowcount


async def invalidate_boundary_pair_analyses_locked(
    session: AsyncSession,
    category_a_id: UUID,
    category_b_id: UUID,
    timestamp: datetime,
) -> int:
    """边界变化只撤销最近 Top1/Top2 为该无序类别对的当前任务。"""
    matching_ids = tuple(
        (
            await session.scalars(
                select(ProductCategoryClassificationAnalysisModel.id)
                .join(
                    ProductCategoryClassificationRunModel,
                    and_(
                        ProductCategoryClassificationRunModel.analysis_id
                        == ProductCategoryClassificationAnalysisModel.id,
                        ProductCategoryClassificationRunModel.run_number
                        == ProductCategoryClassificationAnalysisModel.run_count,
                    ),
                )
                .where(
                    or_(
                        and_(
                            ProductCategoryClassificationRunModel.top1_category_id
                            == category_a_id,
                            ProductCategoryClassificationRunModel.top2_category_id
                            == category_b_id,
                        ),
                        and_(
                            ProductCategoryClassificationRunModel.top1_category_id
                            == category_b_id,
                            ProductCategoryClassificationRunModel.top2_category_id
                            == category_a_id,
                        ),
                    )
                )
            )
        ).all()
    )
    if not matching_ids:
        return 0
    product_ids = tuple(
        (
            await session.scalars(
                select(ProductCategoryClassificationAnalysisModel.product_id).where(
                    ProductCategoryClassificationAnalysisModel.id.in_(matching_ids)
                )
            )
        ).all()
    )
    await session.execute(
        sql_update(ProductModel)
        .where(ProductModel.id.in_(product_ids))
        .values(category_id=None, category_level=None, updated_at=timestamp)
    )
    result = await session.execute(
        sql_update(ProductCategoryClassificationAnalysisModel)
        .where(ProductCategoryClassificationAnalysisModel.id.in_(matching_ids))
        .values(
            status=ProductCategoryClassificationStatus.QUEUED.value,
            machine_decision=ProductCategoryDecision.UNKNOWN.value,
            machine_category_id=None,
            final_decision=ProductCategoryDecision.UNKNOWN.value,
            final_category_id=None,
            decision_source=None,
            review_reason=None,
            failure_stage=None,
            error_code=None,
            version=ProductCategoryClassificationAnalysisModel.version + 1,
            lease_owner=None,
            lease_until=None,
            projection_status=ProductCategoryProjectionStatus.NOT_DONE.value,
            updated_at=timestamp,
        )
    )
    return result.rowcount


class SqlAlchemyProductCategoryClassificationRepository:
    """使用租约与 Product/Category 双指纹保护分类写回。"""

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

    async def claim_next(
        self, worker_id: str, lease_until: datetime
    ) -> ProductCategoryClassificationWorkItem | None:
        normalized_worker = self._validate_lease(worker_id, lease_until)
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._session.scalar(
                    select(ProductCategoryClassificationAnalysisModel)
                    .join(
                        ProductProfileModel,
                        ProductProfileModel.product_id
                        == ProductCategoryClassificationAnalysisModel.product_id,
                    )
                    .where(
                        ProductProfileModel.status == ProductProfileStatus.READY.value,
                        or_(
                            ProductCategoryClassificationAnalysisModel.status
                            == ProductCategoryClassificationStatus.QUEUED.value,
                            and_(
                                ProductCategoryClassificationAnalysisModel.status
                                == ProductCategoryClassificationStatus.RUNNING.value,
                                ProductCategoryClassificationAnalysisModel.lease_until
                                < timestamp,
                            ),
                        ),
                    )
                    .order_by(
                        ProductCategoryClassificationAnalysisModel.updated_at,
                        ProductCategoryClassificationAnalysisModel.id,
                    )
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if analysis is None:
                    return None
                snapshot = await self._load_work_snapshot(analysis, timestamp)
                if snapshot is None:
                    return None
                analysis.status = ProductCategoryClassificationStatus.RUNNING.value
                analysis.lease_owner = normalized_worker
                analysis.lease_until = lease_until
                analysis.attempt_count += 1
                analysis.version += 1
                analysis.failure_stage = None
                analysis.error_code = None
                analysis.updated_at = timestamp
                await self._session.flush()
                return snapshot.model_copy(update={"analysis": self._to_analysis(analysis)})
        except SQLAlchemyError as error:
            raise PersistenceError("Product category classification claim failed") from error

    async def save_machine_run(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        data: ProductCategoryMachineRunData,
    ) -> ProductCategoryClassificationAnalysis:
        normalized_worker = self._validate_worker_id(worker_id)
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(work_item.analysis.id)
                self._require_claim(analysis, work_item, normalized_worker)
                await self._require_current_snapshot(
                    work_item,
                    analysis,
                    timestamp,
                    boundary=data.boundary,
                )
                analysis.run_count += 1
                self._session.add(
                    self._run_model(analysis, work_item, data, timestamp)
                )
                analysis.machine_decision = data.machine_decision.value
                analysis.machine_category_id = data.machine_category_id
                analysis.review_reason = (
                    data.review_reason.value if data.review_reason else None
                )
                analysis.failure_stage = None
                analysis.error_code = None
                product = await self._get_locked_product(analysis.product_id)
                previous_category_id = product.category_id
                if data.machine_decision is ProductCategoryDecision.CATEGORY:
                    category = await self._get_valid_category(data.machine_category_id)
                    product.category_id = category.id
                    product.category_level = category.category_level
                    analysis.final_decision = ProductCategoryDecision.CATEGORY.value
                    analysis.final_category_id = category.id
                    analysis.decision_source = (
                        data.decision_source.value if data.decision_source else None
                    )
                    analysis.status = ProductCategoryClassificationStatus.COMPLETED.value
                else:
                    product.category_id = None
                    product.category_level = None
                    analysis.final_decision = ProductCategoryDecision.UNKNOWN.value
                    analysis.final_category_id = None
                    analysis.decision_source = None
                    analysis.status = (
                        ProductCategoryClassificationStatus.NEEDS_HUMAN_REVIEW.value
                    )
                product.updated_at = timestamp
                analysis.projection_status = ProductCategoryProjectionStatus.NOT_DONE.value
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.version += 1
                analysis.updated_at = timestamp
                await mark_product_compliance_stale_for_categories_locked(
                    self._session,
                    {
                        category_id
                        for category_id in (
                            previous_category_id,
                            product.category_id,
                        )
                        if category_id is not None
                    },
                    timestamp,
                )
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Product category machine run save failed") from error

    async def require_human_review(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        reason: ProductCategoryHumanReviewReason,
    ) -> ProductCategoryClassificationAnalysis:
        normalized_worker = self._validate_worker_id(worker_id)
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(work_item.analysis.id)
                self._require_claim(analysis, work_item, normalized_worker)
                await self._require_current_snapshot(work_item, analysis, timestamp)
                product = await self._get_locked_product(analysis.product_id)
                previous_category_id = product.category_id
                product.category_id = None
                product.category_level = None
                product.updated_at = timestamp
                analysis.status = (
                    ProductCategoryClassificationStatus.NEEDS_HUMAN_REVIEW.value
                )
                analysis.machine_decision = ProductCategoryDecision.UNKNOWN.value
                analysis.machine_category_id = None
                analysis.final_decision = ProductCategoryDecision.UNKNOWN.value
                analysis.final_category_id = None
                analysis.decision_source = None
                analysis.review_reason = reason.value
                analysis.failure_stage = None
                analysis.error_code = None
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.projection_status = ProductCategoryProjectionStatus.NOT_DONE.value
                analysis.version += 1
                analysis.updated_at = timestamp
                await mark_product_compliance_stale_for_categories_locked(
                    self._session,
                    {previous_category_id} if previous_category_id is not None else set(),
                    timestamp,
                )
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Product category human review routing failed") from error

    async def get_by_product_id(
        self, product_id: UUID
    ) -> ProductCategoryClassificationAnalysis | None:
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryClassificationAnalysisModel).where(
                        ProductCategoryClassificationAnalysisModel.product_id
                        == product_id
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product category classification lookup failed") from error
        return self._to_analysis(model) if model is not None else None

    async def list_history(
        self,
        analysis_id: UUID,
        *,
        limit: int,
        before_run_number: int | None = None,
    ) -> tuple[
        tuple[ProductCategoryClassificationRun, ...],
        tuple[ProductCategoryHumanReview, ...],
    ]:
        if not 1 <= limit <= CLASSIFICATION_HISTORY_MAX_LIMIT:
            raise ValueError("classification history limit is invalid")
        run_query = select(ProductCategoryClassificationRunModel).where(
            ProductCategoryClassificationRunModel.analysis_id == analysis_id
        )
        if before_run_number is not None:
            run_query = run_query.where(
                ProductCategoryClassificationRunModel.run_number < before_run_number
            )
        run_query = run_query.order_by(
            ProductCategoryClassificationRunModel.run_number.desc()
        ).limit(limit)
        try:
            async with self._session.begin():
                runs = list((await self._session.scalars(run_query)).all())
                reviews = list(
                    (
                        await self._session.scalars(
                            select(ProductCategoryHumanReviewModel)
                            .where(
                                ProductCategoryHumanReviewModel.analysis_id
                                == analysis_id
                            )
                            .order_by(ProductCategoryHumanReviewModel.created_at.desc())
                            .limit(limit)
                        )
                    ).all()
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product category history lookup failed") from error
        return (
            tuple(self._to_run(item) for item in runs),
            tuple(self._to_review(item) for item in reviews),
        )

    async def save_human_review(
        self,
        analysis_id: UUID,
        *,
        expected_version: int,
        decision: ProductCategoryDecision,
        category_id: UUID | None,
    ) -> ProductCategoryClassificationAnalysis:
        if decision not in {
            ProductCategoryDecision.CATEGORY,
            ProductCategoryDecision.OTHER,
        }:
            raise InvalidProductCategoryReviewError(
                "Human review must decide CATEGORY or OTHER"
            )
        if (decision is ProductCategoryDecision.CATEGORY) != (category_id is not None):
            raise InvalidProductCategoryReviewError(
                "Human category choice is inconsistent"
            )
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(analysis_id)
                if (
                    analysis.status
                    != ProductCategoryClassificationStatus.NEEDS_HUMAN_REVIEW.value
                    or analysis.version != expected_version
                ):
                    raise InvalidProductCategoryReviewError(
                        "Classification is not awaiting this review version"
                    )
                product = await self._get_locked_product(analysis.product_id)
                previous_category_id = product.category_id
                category = (
                    await self._get_valid_category(category_id)
                    if category_id is not None
                    else None
                )
                latest_run_id = await self._session.scalar(
                    select(ProductCategoryClassificationRunModel.id)
                    .where(
                        ProductCategoryClassificationRunModel.analysis_id
                        == analysis.id
                    )
                    .order_by(ProductCategoryClassificationRunModel.run_number.desc())
                    .limit(1)
                )
                self._session.add(
                    ProductCategoryHumanReviewModel(
                        id=self._new_id(),
                        analysis_id=analysis.id,
                        run_id=latest_run_id,
                        analysis_version=expected_version,
                        decision=decision.value,
                        category_id=category_id,
                        created_at=timestamp,
                    )
                )
                product.category_id = category.id if category else None
                product.category_level = category.category_level if category else None
                product.updated_at = timestamp
                analysis.final_decision = decision.value
                analysis.final_category_id = category_id
                analysis.decision_source = (
                    ProductCategoryDecisionSource.HUMAN_REVIEW.value
                )
                analysis.status = ProductCategoryClassificationStatus.COMPLETED.value
                analysis.projection_status = ProductCategoryProjectionStatus.NOT_DONE.value
                analysis.version += 1
                analysis.updated_at = timestamp
                await mark_product_compliance_stale_for_categories_locked(
                    self._session,
                    {
                        current_category_id
                        for current_category_id in (
                            previous_category_id,
                            product.category_id,
                        )
                        if current_category_id is not None
                    },
                    timestamp,
                )
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Product category human review save failed") from error

    async def retry_failed(
        self, analysis_id: UUID
    ) -> ProductCategoryClassificationAnalysis:
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(analysis_id)
                if analysis.status != ProductCategoryClassificationStatus.FAILED.value:
                    raise ProductCategoryClassificationConflictError(
                        "Only failed classification can be retried"
                    )
                analysis.status = ProductCategoryClassificationStatus.QUEUED.value
                analysis.failure_stage = None
                analysis.error_code = None
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.version += 1
                analysis.updated_at = timestamp
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Product category retry failed") from error

    async def mark_failed(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
        *,
        stage: ProductCategoryFailureStage,
        error_code: str,
    ) -> ProductCategoryClassificationAnalysis:
        worker = self._validate_worker_id(worker_id)
        normalized_error = error_code.strip()[:CLASSIFICATION_ERROR_CODE_MAX_LENGTH]
        if not normalized_error:
            raise ValueError("classification error code must not be blank")
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(work_item.analysis.id)
                self._require_claim(analysis, work_item, worker)
                analysis.status = ProductCategoryClassificationStatus.FAILED.value
                analysis.failure_stage = stage.value
                analysis.error_code = normalized_error
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.version += 1
                analysis.updated_at = timestamp
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Product category failure save failed") from error

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        expected_version: int,
        lease_until: datetime,
    ) -> bool:
        worker = self._validate_lease(worker_id, lease_until)
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductCategoryClassificationAnalysisModel)
                    .where(
                        ProductCategoryClassificationAnalysisModel.id == analysis_id,
                        ProductCategoryClassificationAnalysisModel.status
                        == ProductCategoryClassificationStatus.RUNNING.value,
                        ProductCategoryClassificationAnalysisModel.version
                        == expected_version,
                        ProductCategoryClassificationAnalysisModel.lease_owner == worker,
                    )
                    .values(lease_until=lease_until)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product category lease renewal failed") from error
        return result.rowcount == 1

    async def release_lease(
        self, analysis_id: UUID, worker_id: str, expected_version: int
    ) -> bool:
        worker = self._validate_worker_id(worker_id)
        timestamp = self._now()
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductCategoryClassificationAnalysisModel)
                    .where(
                        ProductCategoryClassificationAnalysisModel.id == analysis_id,
                        ProductCategoryClassificationAnalysisModel.status
                        == ProductCategoryClassificationStatus.RUNNING.value,
                        ProductCategoryClassificationAnalysisModel.version
                        == expected_version,
                        ProductCategoryClassificationAnalysisModel.lease_owner == worker,
                    )
                    .values(
                        status=ProductCategoryClassificationStatus.QUEUED.value,
                        lease_owner=None,
                        lease_until=None,
                        version=expected_version + 1,
                        updated_at=timestamp,
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product category lease release failed") from error
        return result.rowcount == 1

    async def claim_pending_projection(self) -> ProductCategoryProjectionWorkItem | None:
        """短事务读取一个待同步投影；重复领取安全，ES 条件更新本身保持幂等。"""
        try:
            async with self._session.begin():
                analysis = await self._session.scalar(
                    select(ProductCategoryClassificationAnalysisModel)
                    .where(
                        ProductCategoryClassificationAnalysisModel.projection_status
                        == ProductCategoryProjectionStatus.NOT_DONE.value
                    )
                    .order_by(ProductCategoryClassificationAnalysisModel.updated_at)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if analysis is None:
                    return None
                semantics = tuple(
                    self._to_semantic(item)
                    for item in (
                        await self._session.scalars(
                            select(ProductSemanticTextModel)
                            .where(ProductSemanticTextModel.product_id == analysis.product_id)
                            .order_by(ProductSemanticTextModel.sequence_no)
                        )
                    ).all()
                )
                profile = await self._session.scalar(
                    select(ProductProfileModel).where(
                        ProductProfileModel.product_id == analysis.product_id
                    )
                )
                embeddings = (
                    tuple(
                        self._to_embedding(item)
                        for item in (
                            await self._session.scalars(
                                select(ProductProfileEmbeddingModel).where(
                                    ProductProfileEmbeddingModel.profile_id == profile.id
                                )
                            )
                        ).all()
                    )
                    if profile is not None
                    else ()
                )
                if not semantics:
                    # 未建立任何 Product 原文向量时不存在可同步的 ES 文档，空投影即为完成。
                    analysis.projection_status = ProductCategoryProjectionStatus.DONE.value
                    analysis.updated_at = self._now()
                    await self._session.flush()
                    return None
                return ProductCategoryProjectionWorkItem(
                    analysis_id=analysis.id,
                    analysis_version=analysis.version,
                    product_id=analysis.product_id,
                    category_id=analysis.final_category_id,
                    semantic_texts=semantics,
                    product_profile_embeddings=embeddings,
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product category projection claim failed") from error

    async def complete_projection(self, work_item: ProductCategoryProjectionWorkItem) -> bool:
        """只有分类版本和最终类别仍与 ES 输入一致时才确认投影完成。"""
        timestamp = self._now()
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductCategoryClassificationAnalysisModel)
                    .where(
                        ProductCategoryClassificationAnalysisModel.id == work_item.analysis_id,
                        ProductCategoryClassificationAnalysisModel.version == work_item.analysis_version,
                        ProductCategoryClassificationAnalysisModel.final_category_id.is_not_distinct_from(work_item.category_id),
                        ProductCategoryClassificationAnalysisModel.projection_status
                        == ProductCategoryProjectionStatus.NOT_DONE.value,
                    )
                    .values(
                        projection_status=ProductCategoryProjectionStatus.DONE.value,
                        updated_at=timestamp,
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product category projection completion failed") from error
        return result.rowcount == 1

    async def _load_work_snapshot(
        self,
        analysis: ProductCategoryClassificationAnalysisModel,
        timestamp: datetime,
    ) -> ProductCategoryClassificationWorkItem | None:
        product = await self._session.scalar(
            select(ProductModel).where(ProductModel.id == analysis.product_id)
        )
        profile = await self._session.scalar(
            select(ProductProfileModel).where(
                ProductProfileModel.product_id == analysis.product_id
            )
        )
        if (
            product is None
            or profile is None
            or profile.status != ProductProfileStatus.READY.value
        ):
            return None
        profile_features = list(
            (
                await self._session.scalars(
                    select(ProductProfileFeatureModel).where(
                        ProductProfileFeatureModel.profile_id == profile.id
                    )
                )
            ).all()
        )
        profile_embeddings = list(
            (
                await self._session.scalars(
                    select(ProductProfileEmbeddingModel).where(
                        ProductProfileEmbeddingModel.profile_id == profile.id,
                        ProductProfileEmbeddingModel.vector_type.in_(
                            tuple(item.value for item in ProductProfileAspect)
                        ),
                    )
                )
            ).all()
        )
        semantics = list(
            (
                await self._session.scalars(
                    select(ProductSemanticTextModel)
                    .where(ProductSemanticTextModel.product_id == product.id)
                    .order_by(ProductSemanticTextModel.sequence_no)
                )
            ).all()
        )
        categories = list(
            (
                await self._session.scalars(
                    select(ProductCategoryModel).where(
                        ProductCategoryModel.name.in_(CLASSIFICATION_CATEGORY_NAMES),
                        ProductCategoryModel.status == CategoryStatus.DONE.value,
                        ProductCategoryModel.embedding_status
                        == CategoryEmbeddingStatus.DONE.value,
                    )
                )
            ).all()
        )
        if len(categories) != len(CLASSIFICATION_CATEGORY_NAMES):
            return None
        category_by_id = {item.id: item for item in categories}
        category_features = list(
            (
                await self._session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id.in_(category_by_id),
                        ProductCategoryFeatureModel.aspect.in_(
                            tuple(item.value for item in ProductProfileAspect)
                        ),
                    )
                )
            ).all()
        )
        if len(category_features) != len(CLASSIFICATION_CATEGORY_NAMES) * len(
            ProductProfileAspect
        ):
            return None
        vectors: list[ClassificationCategoryVectorReference] = []
        for item in category_features:
            category = category_by_id[item.category_id]
            if (
                item.embedding_source_hash is None
                or item.embedding_model_name is None
                or item.embedding_dimension is None
            ):
                return None
            aspect = ProductProfileAspect(item.aspect)
            vectors.append(
                ClassificationCategoryVectorReference(
                    category_id=category.id,
                    category_name=category.name,
                    category_level=category.category_level,
                    aspect=aspect,
                    document_id=build_category_vector_es_document_id(
                        category.id, CategoryVectorType(aspect.value)
                    ),
                    source_hash=item.embedding_source_hash,
                    generation=category.embedding_generation,
                    model_name=item.embedding_model_name,
                    dimension=item.embedding_dimension,
                )
            )
        category_ids = tuple(category_by_id)
        boundaries = list(
            (
                await self._session.scalars(
                    select(ProductCategoryBoundaryModel).where(
                        ProductCategoryBoundaryModel.status == BoundaryStatus.DONE.value,
                        ProductCategoryBoundaryModel.category_a_id.in_(category_ids),
                        ProductCategoryBoundaryModel.category_b_id.in_(category_ids),
                    )
                )
            ).all()
        )
        domain_profile = self._to_profile(profile, product, profile_features)
        domain_embeddings = tuple(
            self._to_embedding(item) for item in profile_embeddings
        )
        if len(domain_embeddings) != len(ProductProfileAspect):
            return None
        domain_vectors = tuple(vectors)
        return ProductCategoryClassificationWorkItem(
            analysis=self._to_analysis(analysis),
            product_profile=domain_profile,
            semantic_texts=tuple(self._to_semantic(item) for item in semantics),
            product_profile_embeddings=domain_embeddings,
            category_vectors=domain_vectors,
            boundaries=tuple(self._to_boundary(item) for item in boundaries),
            product_profile_fingerprint=build_product_classification_profile_fingerprint(
                domain_profile, domain_embeddings
            ),
            taxonomy_fingerprint=build_category_taxonomy_fingerprint(domain_vectors),
            claimed_at=timestamp,
        )

    async def _require_current_snapshot(
        self,
        work_item: ProductCategoryClassificationWorkItem,
        analysis: ProductCategoryClassificationAnalysisModel,
        timestamp: datetime,
        *,
        boundary: CategoryBoundary | None = None,
    ) -> None:
        current = await self._load_work_snapshot(analysis, timestamp)
        current_boundary = (
            next(
                (item for item in current.boundaries if item.id == boundary.id),
                None,
            )
            if current is not None and boundary is not None
            else boundary
        )
        if (
            current is None
            or current.product_profile_fingerprint
            != work_item.product_profile_fingerprint
            or current.taxonomy_fingerprint != work_item.taxonomy_fingerprint
            or current_boundary != boundary
        ):
            await invalidate_product_category_analysis_locked(
                self._session,
                analysis.product_id,
                timestamp,
                new_id=self._new_id,
            )
            raise ProductCategoryClassificationConflictError(
                "Classification input snapshot changed"
            )

    def _run_model(
        self,
        analysis: ProductCategoryClassificationAnalysisModel,
        work_item: ProductCategoryClassificationWorkItem,
        data: ProductCategoryMachineRunData,
        timestamp: datetime,
    ) -> ProductCategoryClassificationRunModel:
        scoring = data.scoring
        return ProductCategoryClassificationRunModel(
            id=self._new_id(),
            analysis_id=analysis.id,
            run_number=analysis.run_count,
            product_profile_generation=work_item.product_profile.generation,
            product_profile_fingerprint=work_item.product_profile_fingerprint,
            taxonomy_fingerprint=work_item.taxonomy_fingerprint,
            weights={key.value: str(value) for key, value in data.weights.items()},
            score_threshold=data.score_threshold,
            ambiguity_margin=data.ambiguity_margin,
            scores=[item.model_dump(mode="json") for item in data.scores],
            top1_category_id=scoring.top1.category_id,
            top1_category_name=scoring.top1.category_name,
            top1_score=scoring.top1.total_score,
            top2_category_id=scoring.top2.category_id,
            top2_category_name=scoring.top2.category_name,
            top2_score=scoring.top2.total_score,
            score_gap=scoring.score_gap,
            scoring_route=scoring.route.value,
            boundary_id=data.boundary.id if data.boundary else None,
            boundary_snapshot=(
                data.boundary.model_dump(mode="json") if data.boundary else None
            ),
            rag_evidence=[item.model_dump(mode="json") for item in data.rag_evidence],
            llm_decision=data.llm_decision,
            llm_model=data.llm_model,
            prompt_version=data.prompt_version,
            machine_decision=data.machine_decision.value,
            machine_category_id=data.machine_category_id,
            decision_source=data.decision_source.value if data.decision_source else None,
            review_reason=data.review_reason.value if data.review_reason else None,
            created_at=timestamp,
        )

    async def _get_locked_analysis(
        self, analysis_id: UUID
    ) -> ProductCategoryClassificationAnalysisModel:
        model = await self._session.scalar(
            select(ProductCategoryClassificationAnalysisModel)
            .where(ProductCategoryClassificationAnalysisModel.id == analysis_id)
            .with_for_update()
        )
        if model is None:
            raise ProductCategoryClassificationConflictError(
                "Classification analysis does not exist"
            )
        return model

    async def _get_locked_product(self, product_id: UUID) -> ProductModel:
        model = await self._session.scalar(
            select(ProductModel).where(ProductModel.id == product_id).with_for_update()
        )
        if model is None:
            raise ProductCategoryClassificationConflictError("Product does not exist")
        return model

    async def _get_valid_category(
        self, category_id: UUID | None
    ) -> ProductCategoryModel:
        if category_id is None:
            raise ProductCategoryClassificationConflictError("Category is required")
        model = await self._session.scalar(
            select(ProductCategoryModel).where(
                ProductCategoryModel.id == category_id,
                ProductCategoryModel.name.in_(CLASSIFICATION_CATEGORY_NAMES),
                ProductCategoryModel.status == CategoryStatus.DONE.value,
            )
        )
        if model is None:
            raise InvalidProductCategoryReviewError(
                "Selected category is not an active classification category"
            )
        return model

    @staticmethod
    def _require_claim(
        model: ProductCategoryClassificationAnalysisModel,
        work_item: ProductCategoryClassificationWorkItem,
        worker_id: str,
    ) -> None:
        if (
            model.status != ProductCategoryClassificationStatus.RUNNING.value
            or model.version != work_item.analysis.version
            or model.lease_owner != worker_id
        ):
            raise ProductCategoryClassificationConflictError(
                "Classification claim is stale or lost"
            )

    def _validate_lease(self, worker_id: str, lease_until: datetime) -> str:
        normalized = self._validate_worker_id(worker_id)
        if lease_until.tzinfo is None or lease_until <= self._now():
            raise ValueError(
                "classification lease deadline must be a future aware datetime"
            )
        return normalized

    @staticmethod
    def _validate_worker_id(worker_id: str) -> str:
        normalized = worker_id.strip()
        if not normalized or len(normalized) > EMBEDDING_LEASE_OWNER_MAX_LENGTH:
            raise ValueError("classification worker id is invalid")
        return normalized

    @staticmethod
    def _to_analysis(
        model: ProductCategoryClassificationAnalysisModel,
    ) -> ProductCategoryClassificationAnalysis:
        return ProductCategoryClassificationAnalysis(
            id=model.id,
            product_id=model.product_id,
            status=model.status,
            machine_decision=model.machine_decision,
            machine_category_id=model.machine_category_id,
            final_decision=model.final_decision,
            final_category_id=model.final_category_id,
            decision_source=model.decision_source,
            review_reason=model.review_reason,
            failure_stage=model.failure_stage,
            error_code=model.error_code,
            version=model.version,
            run_count=model.run_count,
            attempt_count=model.attempt_count,
            projection_status=model.projection_status,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    @staticmethod
    def _to_product(model: ProductModel) -> Product:
        return Product(
            id=model.id,
            category_id=model.category_id,
            category_level=model.category_level,
            document_id=model.document_id,
            name=model.name,
            model=model.model,
            source_object_key=model.source_object_key,
            source_hash=model.source_hash,
            status=model.status,
            embedding_status=model.embedding_status,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    @classmethod
    def _to_profile(
        cls,
        profile: ProductProfileModel,
        product: ProductModel,
        features: list[ProductProfileFeatureModel],
    ) -> ProductProfile:
        return ProductProfile(
            id=profile.id,
            product=cls._to_product(product),
            status=profile.status,
            generation=profile.generation,
            source_fingerprint=profile.source_fingerprint,
            comprehensive_text=profile.comprehensive_text,
            features=tuple(
                ProductProfileFeature(
                    id=item.id,
                    profile_id=item.profile_id,
                    aspect=item.aspect,
                    content=item.content,
                    has_content=item.has_content,
                    evidence_document_ids=tuple(item.evidence_document_ids),
                    retrieval_evidence=tuple(
                        ProductProfileRetrievalEvidence.model_validate(value)
                        for value in item.retrieval_evidence
                    ),
                    created_at=item.created_at,
                    updated_at=item.updated_at,
                )
                for item in features
            ),
            extractor_model=profile.extractor_model,
            rerank_model=profile.rerank_model,
            prompt_version=profile.prompt_version,
            failure_stage=profile.failure_stage,
            error_code=profile.error_code,
            embedded_at=profile.embedded_at,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
        )

    @staticmethod
    def _to_embedding(
        model: ProductProfileEmbeddingModel,
    ) -> ProductProfileEmbeddingMetadata:
        item = ProductProfileEmbeddingMetadata(
            vector_type=model.vector_type,
            source_text=model.source_text,
            generation=model.generation,
            model_name=model.model_name,
            dimension=model.dimension,
        )
        if item.source_hash != model.source_hash:
            raise PersistenceError(
                "Stored product profile embedding hash is inconsistent"
            )
        return item

    @staticmethod
    def _to_semantic(model: ProductSemanticTextModel) -> ProductSemanticText:
        item = ProductSemanticText(
            id=model.id,
            product_id=model.product_id,
            sequence_no=model.sequence_no,
            semantic_text=model.semantic_text,
            source_refs=tuple(
                ProductSourceReference.model_validate(value)
                for value in model.source_refs
            ),
            embedding_model=model.embedding_model,
            embedding_dimension=model.embedding_dimension,
            es_document_id=model.es_document_id,
            embedding_status=ProductEmbeddingStatus(model.embedding_status),
            embedding_generation=model.embedding_generation,
            error_code=model.error_code,
            embedded_at=model.embedded_at,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )
        if item.source_hash != model.source_hash:
            raise PersistenceError("Stored product semantic hash is inconsistent")
        return item

    @staticmethod
    def _to_boundary(model: ProductCategoryBoundaryModel) -> CategoryBoundary:
        return CategoryBoundary(
            id=model.id,
            category_a_id=model.category_a_id,
            category_b_id=model.category_b_id,
            category_a_features=tuple(model.category_a_features),
            category_b_features=tuple(model.category_b_features),
            status=model.status,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    @staticmethod
    def _to_run(
        model: ProductCategoryClassificationRunModel,
    ) -> ProductCategoryClassificationRun:
        scores = tuple(CategoryScore.model_validate(item) for item in model.scores)
        scoring = CategoryScoringDecision(
            route=CategoryScoringRoute(model.scoring_route),
            top1=scores[0],
            top2=scores[1],
            score_gap=model.score_gap,
        )
        data = ProductCategoryMachineRunData(
            scoring=scoring,
            scores=scores,
            weights={
                ProductProfileAspect(key): Decimal(value)
                for key, value in model.weights.items()
            },
            score_threshold=model.score_threshold,
            ambiguity_margin=model.ambiguity_margin,
            machine_decision=model.machine_decision,
            machine_category_id=model.machine_category_id,
            decision_source=model.decision_source,
            review_reason=model.review_reason,
            boundary=(
                CategoryBoundary.model_validate(model.boundary_snapshot)
                if model.boundary_snapshot is not None
                else None
            ),
            rag_evidence=tuple(
                ProductCategoryRagEvidence.model_validate(item)
                for item in model.rag_evidence
            ),
            llm_decision=model.llm_decision,
            llm_model=model.llm_model,
            prompt_version=model.prompt_version,
        )
        return ProductCategoryClassificationRun(
            id=model.id,
            analysis_id=model.analysis_id,
            run_number=model.run_number,
            product_profile_generation=model.product_profile_generation,
            product_profile_fingerprint=model.product_profile_fingerprint,
            taxonomy_fingerprint=model.taxonomy_fingerprint,
            data=data,
            created_at=model.created_at,
        )

    @staticmethod
    def _to_review(model: ProductCategoryHumanReviewModel) -> ProductCategoryHumanReview:
        return ProductCategoryHumanReview(
            id=model.id,
            analysis_id=model.analysis_id,
            run_id=model.run_id,
            analysis_version=model.analysis_version,
            decision=model.decision,
            category_id=model.category_id,
            created_at=model.created_at,
        )
