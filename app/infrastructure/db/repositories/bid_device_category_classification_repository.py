from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update as sql_update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAnalysis,
    BidDeviceCategoryCandidate,
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryDecisionSource,
    BidDeviceCategoryFailureStage,
    BidDeviceCategoryHumanReview,
    BidDeviceCategoryMachineRunData,
    BidDeviceCategoryRun,
    BidDeviceCategoryVectorReference,
    BidDeviceCategoryWorkItem,
    build_device_category_taxonomy_fingerprint,
    build_device_input_fingerprint,
)
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
)
from app.domain.category_profile import (
    CategoryEmbeddingStatus,
    CategorySemanticAspect,
    CategoryStatus,
)
from app.domain.product_category_classification import CLASSIFICATION_CATEGORY_NAMES
from app.infrastructure.db.models.bid_device_category_classification import (
    DEVICE_CATEGORY_ERROR_CODE_MAX_LENGTH,
    BidDeviceCategoryClassificationAnalysisModel,
    BidDeviceCategoryClassificationRunModel,
    BidDeviceCategoryHumanReviewModel,
)
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
    TenderDeviceFactModel,
    TenderDeviceModel,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)
from app.infrastructure.db.repositories.bid_device_product_compliance_repository import (
    mark_all_product_compliance_stale_locked,
    mark_product_compliance_stale_for_device_locked,
)
from app.shared.constants import (
    EMBEDDING_LEASE_OWNER_MAX_LENGTH,
    MAX_BID_DEVICE_CATEGORY_HISTORY_PAGE_SIZE,
)
from app.shared.exceptions import (
    BidDeviceCategoryClassificationConflictError,
    InvalidBidDeviceCategoryReviewError,
    PersistenceError,
)


async def ensure_bid_device_category_analysis_locked(
    session: AsyncSession,
    device_id: UUID,
    timestamp: datetime,
    *,
    new_id: Callable[[], UUID] = uuid4,
) -> BidDeviceCategoryClassificationAnalysisModel:
    """调用方事务内为一台设备幂等创建唯一的待分类任务。"""
    model = await session.scalar(
        select(BidDeviceCategoryClassificationAnalysisModel)
        .where(BidDeviceCategoryClassificationAnalysisModel.device_id == device_id)
        .with_for_update()
    )
    if model is not None:
        return model
    model = BidDeviceCategoryClassificationAnalysisModel(
        id=new_id(),
        device_id=device_id,
        status=BidDeviceCategoryClassificationStatus.QUEUED.value,
        machine_decision=BidDeviceCategoryDecision.UNKNOWN.value,
        machine_category_id=None,
        final_decision=BidDeviceCategoryDecision.UNKNOWN.value,
        final_category_id=None,
        decision_source=None,
        review_reason=None,
        failure_stage=None,
        error_code=None,
        version=1,
        generation=1,
        run_count=0,
        attempt_count=0,
        lease_owner=None,
        lease_until=None,
        created_at=timestamp,
        updated_at=timestamp,
    )
    session.add(model)
    await session.flush()
    return model


async def invalidate_all_bid_device_category_analyses_locked(
    session: AsyncSession,
    timestamp: datetime,
) -> int:
    """类别名称词典或五类画像变化时撤销全部设备当前结论。"""
    result = await session.execute(
        sql_update(BidDeviceCategoryClassificationAnalysisModel).values(
            status=BidDeviceCategoryClassificationStatus.QUEUED.value,
            machine_decision=BidDeviceCategoryDecision.UNKNOWN.value,
            machine_category_id=None,
            final_decision=BidDeviceCategoryDecision.UNKNOWN.value,
            final_category_id=None,
            decision_source=None,
            review_reason=None,
            failure_stage=None,
            error_code=None,
            version=BidDeviceCategoryClassificationAnalysisModel.version + 1,
            generation=BidDeviceCategoryClassificationAnalysisModel.generation + 1,
            lease_owner=None,
            lease_until=None,
            updated_at=timestamp,
        )
    )
    await mark_all_product_compliance_stale_locked(session, timestamp)
    return result.rowcount


class SqlAlchemyBidDeviceCategoryClassificationRepository:
    """用设备/类别双指纹和排他租约保护异步分类写回。"""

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
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> BidDeviceCategoryWorkItem | None:
        worker = self._validate_lease(worker_id, lease_until)
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._session.scalar(
                    select(BidDeviceCategoryClassificationAnalysisModel)
                    .where(
                        or_(
                            BidDeviceCategoryClassificationAnalysisModel.status
                            == BidDeviceCategoryClassificationStatus.QUEUED.value,
                            and_(
                                BidDeviceCategoryClassificationAnalysisModel.status
                                == BidDeviceCategoryClassificationStatus.RUNNING.value,
                                BidDeviceCategoryClassificationAnalysisModel.lease_until
                                < timestamp,
                            ),
                        )
                    )
                    .order_by(
                        BidDeviceCategoryClassificationAnalysisModel.updated_at,
                        BidDeviceCategoryClassificationAnalysisModel.id,
                    )
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if analysis is None:
                    return None
                snapshot = await self._load_work_snapshot(analysis, timestamp)
                if snapshot is None:
                    return None
                analysis.status = BidDeviceCategoryClassificationStatus.RUNNING.value
                analysis.lease_owner = worker
                analysis.lease_until = lease_until
                analysis.attempt_count += 1
                analysis.version += 1
                analysis.failure_stage = None
                analysis.error_code = None
                analysis.updated_at = timestamp
                await self._session.flush()
                return snapshot.model_copy(
                    update={"analysis": self._to_analysis(analysis)}
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category claim failed") from error

    async def save_machine_run(
        self,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
        data: BidDeviceCategoryMachineRunData,
    ) -> BidDeviceCategoryAnalysis:
        worker = self._validate_worker_id(worker_id)
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(work_item.analysis.id)
                self._require_claim(analysis, work_item, worker)
                await self._require_current_snapshot(work_item, analysis, timestamp)
                if data.machine_decision is BidDeviceCategoryDecision.CATEGORY:
                    await self._get_valid_category(data.machine_category_id)
                analysis.run_count += 1
                self._session.add(
                    BidDeviceCategoryClassificationRunModel(
                        id=self._new_id(),
                        analysis_id=analysis.id,
                        run_number=analysis.run_count,
                        device_input_fingerprint=work_item.device_input_fingerprint,
                        taxonomy_fingerprint=work_item.taxonomy_fingerprint,
                        run_data=data.model_dump(mode="json"),
                        created_at=timestamp,
                    )
                )
                analysis.machine_decision = data.machine_decision.value
                analysis.machine_category_id = data.machine_category_id
                analysis.review_reason = (
                    data.review_reason.value if data.review_reason else None
                )
                analysis.failure_stage = None
                analysis.error_code = None
                if data.machine_decision is BidDeviceCategoryDecision.CATEGORY:
                    analysis.status = BidDeviceCategoryClassificationStatus.COMPLETED.value
                    analysis.final_decision = BidDeviceCategoryDecision.CATEGORY.value
                    analysis.final_category_id = data.machine_category_id
                    analysis.decision_source = data.decision_source.value
                else:
                    analysis.status = (
                        BidDeviceCategoryClassificationStatus.NEEDS_HUMAN_REVIEW.value
                    )
                    analysis.final_decision = BidDeviceCategoryDecision.UNKNOWN.value
                    analysis.final_category_id = None
                    analysis.decision_source = None
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.version += 1
                analysis.updated_at = timestamp
                await mark_product_compliance_stale_for_device_locked(
                    self._session,
                    analysis.device_id,
                    timestamp,
                )
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category result save failed") from error

    async def mark_failed(
        self,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
        *,
        stage: BidDeviceCategoryFailureStage,
        error_code: str,
    ) -> BidDeviceCategoryAnalysis:
        worker = self._validate_worker_id(worker_id)
        normalized_error = error_code.strip()[:DEVICE_CATEGORY_ERROR_CODE_MAX_LENGTH]
        if not normalized_error:
            raise ValueError("device category error code must not be blank")
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(work_item.analysis.id)
                self._require_claim(analysis, work_item, worker)
                analysis.status = BidDeviceCategoryClassificationStatus.FAILED.value
                analysis.failure_stage = stage.value
                analysis.error_code = normalized_error
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.version += 1
                analysis.updated_at = timestamp
                await mark_product_compliance_stale_for_device_locked(
                    self._session,
                    analysis.device_id,
                    timestamp,
                )
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category failure save failed") from error

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool:
        worker = self._validate_lease(worker_id, lease_until)
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(BidDeviceCategoryClassificationAnalysisModel)
                    .where(
                        BidDeviceCategoryClassificationAnalysisModel.id == analysis_id,
                        BidDeviceCategoryClassificationAnalysisModel.status
                        == BidDeviceCategoryClassificationStatus.RUNNING.value,
                        BidDeviceCategoryClassificationAnalysisModel.generation
                        == generation,
                        BidDeviceCategoryClassificationAnalysisModel.lease_owner
                        == worker,
                    )
                    .values(lease_until=lease_until)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category lease renewal failed") from error
        return result.rowcount == 1

    async def get_by_device_id(
        self,
        device_id: UUID,
    ) -> BidDeviceCategoryAnalysis | None:
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(BidDeviceCategoryClassificationAnalysisModel).where(
                        BidDeviceCategoryClassificationAnalysisModel.device_id
                        == device_id
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category lookup failed") from error
        return self._to_analysis(model) if model is not None else None

    async def get_by_document_and_device(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> BidDeviceCategoryAnalysis | None:
        """以文档和设备双重条件查询，防止跨招标文件访问分类任务。"""
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(BidDeviceCategoryClassificationAnalysisModel)
                    .join(
                        TenderDeviceModel,
                        TenderDeviceModel.id
                        == BidDeviceCategoryClassificationAnalysisModel.device_id,
                    )
                    .join(
                        BidDeviceLibraryExtractionModel,
                        BidDeviceLibraryExtractionModel.id
                        == TenderDeviceModel.extraction_id,
                    )
                    .where(
                        BidDeviceLibraryExtractionModel.document_id == document_id,
                        TenderDeviceModel.id == device_id,
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError(
                "Bid device category scoped lookup failed"
            ) from error
        return self._to_analysis(model) if model is not None else None

    async def list_by_document(
        self,
        document_id: UUID,
        *,
        offset: int,
        limit: int,
    ) -> tuple[int, tuple[BidDeviceCategoryAnalysis, ...]]:
        """按招标文件分页列出设备分类，顺序与设备提取顺序一致。"""
        if offset < 0 or limit <= 0:
            raise ValueError("device category pagination values are invalid")
        condition = BidDeviceLibraryExtractionModel.document_id == document_id
        try:
            async with self._session.begin():
                base_join = (
                    select(BidDeviceCategoryClassificationAnalysisModel)
                    .join(
                        TenderDeviceModel,
                        TenderDeviceModel.id
                        == BidDeviceCategoryClassificationAnalysisModel.device_id,
                    )
                    .join(
                        BidDeviceLibraryExtractionModel,
                        BidDeviceLibraryExtractionModel.id
                        == TenderDeviceModel.extraction_id,
                    )
                    .where(condition)
                )
                total = int(
                    await self._session.scalar(
                        select(
                            func.count(
                                BidDeviceCategoryClassificationAnalysisModel.id
                            )
                        )
                        .select_from(BidDeviceCategoryClassificationAnalysisModel)
                        .join(
                            TenderDeviceModel,
                            TenderDeviceModel.id
                            == BidDeviceCategoryClassificationAnalysisModel.device_id,
                        )
                        .join(
                            BidDeviceLibraryExtractionModel,
                            BidDeviceLibraryExtractionModel.id
                            == TenderDeviceModel.extraction_id,
                        )
                        .where(condition)
                    )
                    or 0
                )
                models = list(
                    (
                        await self._session.scalars(
                            base_join.order_by(TenderDeviceModel.sequence_no)
                            .offset(offset)
                            .limit(limit)
                        )
                    ).all()
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category listing failed") from error
        return total, tuple(self._to_analysis(item) for item in models)

    async def list_by_extraction(
        self,
        extraction_id: UUID,
        *,
        offset: int,
        limit: int,
    ) -> tuple[int, tuple[BidDeviceCategoryAnalysis, ...]]:
        if offset < 0 or limit <= 0:
            raise ValueError("device category pagination values are invalid")
        condition = TenderDeviceModel.extraction_id == extraction_id
        try:
            async with self._session.begin():
                total = int(
                    await self._session.scalar(
                        select(func.count(BidDeviceCategoryClassificationAnalysisModel.id))
                        .join(
                            TenderDeviceModel,
                            TenderDeviceModel.id
                            == BidDeviceCategoryClassificationAnalysisModel.device_id,
                        )
                        .where(condition)
                    )
                    or 0
                )
                models = list(
                    (
                        await self._session.scalars(
                            select(BidDeviceCategoryClassificationAnalysisModel)
                            .join(
                                TenderDeviceModel,
                                TenderDeviceModel.id
                                == BidDeviceCategoryClassificationAnalysisModel.device_id,
                            )
                            .where(condition)
                            .order_by(TenderDeviceModel.sequence_no)
                            .offset(offset)
                            .limit(limit)
                        )
                    ).all()
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category listing failed") from error
        return total, tuple(self._to_analysis(item) for item in models)

    async def list_history(
        self,
        analysis_id: UUID,
        *,
        limit: int,
    ) -> tuple[
        tuple[BidDeviceCategoryRun, ...],
        tuple[BidDeviceCategoryHumanReview, ...],
    ]:
        if not 1 <= limit <= MAX_BID_DEVICE_CATEGORY_HISTORY_PAGE_SIZE:
            raise ValueError("device category history limit is invalid")
        try:
            async with self._session.begin():
                runs = list(
                    (
                        await self._session.scalars(
                            select(BidDeviceCategoryClassificationRunModel)
                            .where(
                                BidDeviceCategoryClassificationRunModel.analysis_id
                                == analysis_id
                            )
                            .order_by(
                                BidDeviceCategoryClassificationRunModel.run_number.desc()
                            )
                            .limit(limit)
                        )
                    ).all()
                )
                reviews = list(
                    (
                        await self._session.scalars(
                            select(BidDeviceCategoryHumanReviewModel)
                            .where(
                                BidDeviceCategoryHumanReviewModel.analysis_id
                                == analysis_id
                            )
                            .order_by(
                                BidDeviceCategoryHumanReviewModel.created_at.desc()
                            )
                            .limit(limit)
                        )
                    ).all()
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category history lookup failed") from error
        return (
            tuple(self._to_run(item) for item in runs),
            tuple(self._to_review(item) for item in reviews),
        )

    async def save_human_review(
        self,
        analysis_id: UUID,
        *,
        expected_version: int,
        decision: BidDeviceCategoryDecision,
        category_id: UUID | None,
    ) -> BidDeviceCategoryAnalysis:
        if decision not in {
            BidDeviceCategoryDecision.CATEGORY,
            BidDeviceCategoryDecision.OTHER,
        }:
            raise InvalidBidDeviceCategoryReviewError(
                "Human review must decide CATEGORY or OTHER"
            )
        if (decision is BidDeviceCategoryDecision.CATEGORY) != (
            category_id is not None
        ):
            raise InvalidBidDeviceCategoryReviewError(
                "Human device category choice is inconsistent"
            )
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(analysis_id)
                if (
                    analysis.status
                    != BidDeviceCategoryClassificationStatus.NEEDS_HUMAN_REVIEW.value
                    or analysis.version != expected_version
                ):
                    raise InvalidBidDeviceCategoryReviewError(
                        "Device classification is not awaiting this review version"
                    )
                if category_id is not None:
                    await self._get_valid_category(category_id)
                latest_run_id = await self._session.scalar(
                    select(BidDeviceCategoryClassificationRunModel.id)
                    .where(
                        BidDeviceCategoryClassificationRunModel.analysis_id
                        == analysis.id
                    )
                    .order_by(
                        BidDeviceCategoryClassificationRunModel.run_number.desc()
                    )
                    .limit(1)
                )
                self._session.add(
                    BidDeviceCategoryHumanReviewModel(
                        id=self._new_id(),
                        analysis_id=analysis.id,
                        run_id=latest_run_id,
                        analysis_version=expected_version,
                        decision=decision.value,
                        category_id=category_id,
                        created_at=timestamp,
                    )
                )
                analysis.status = BidDeviceCategoryClassificationStatus.COMPLETED.value
                analysis.final_decision = decision.value
                analysis.final_category_id = category_id
                analysis.decision_source = (
                    BidDeviceCategoryDecisionSource.HUMAN_REVIEW.value
                )
                analysis.version += 1
                analysis.updated_at = timestamp
                await mark_product_compliance_stale_for_device_locked(
                    self._session,
                    analysis.device_id,
                    timestamp,
                )
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category review save failed") from error

    async def retry_failed(
        self,
        analysis_id: UUID,
    ) -> BidDeviceCategoryAnalysis:
        timestamp = self._now()
        try:
            async with self._session.begin():
                analysis = await self._get_locked_analysis(analysis_id)
                if analysis.status != BidDeviceCategoryClassificationStatus.FAILED.value:
                    raise BidDeviceCategoryClassificationConflictError(
                        "Only failed device classification can be retried"
                    )
                analysis.status = BidDeviceCategoryClassificationStatus.QUEUED.value
                analysis.failure_stage = None
                analysis.error_code = None
                analysis.lease_owner = None
                analysis.lease_until = None
                analysis.generation += 1
                analysis.version += 1
                analysis.updated_at = timestamp
                await self._session.flush()
                return self._to_analysis(analysis)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device category retry failed") from error

    async def _load_work_snapshot(
        self,
        analysis: BidDeviceCategoryClassificationAnalysisModel,
        timestamp: datetime,
    ) -> BidDeviceCategoryWorkItem | None:
        device = await self._session.scalar(
            select(TenderDeviceModel).where(TenderDeviceModel.id == analysis.device_id)
        )
        if device is None:
            return None
        fact_models = list(
            (
                await self._session.scalars(
                    select(TenderDeviceFactModel)
                    .where(TenderDeviceFactModel.device_id == device.id)
                    .order_by(TenderDeviceFactModel.sequence_no)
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
        feature_models = list(
            (
                await self._session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id.in_(category_by_id),
                        ProductCategoryFeatureModel.aspect.in_(
                            tuple(item.value for item in CategorySemanticAspect)
                        ),
                    )
                )
            ).all()
        )
        expected_feature_count = len(categories) * len(CategorySemanticAspect)
        if len(feature_models) != expected_feature_count:
            return None
        features_by_category: dict[UUID, dict[CategorySemanticAspect, str]] = {
            category.id: {} for category in categories
        }
        vectors: list[BidDeviceCategoryVectorReference] = []
        for item in feature_models:
            category = category_by_id[item.category_id]
            if (
                item.embedding_source_hash is None
                or item.embedding_model_name is None
                or item.embedding_dimension is None
            ):
                return None
            aspect = CategorySemanticAspect(item.aspect)
            features_by_category[category.id][aspect] = item.content
            vectors.append(
                BidDeviceCategoryVectorReference(
                    category_id=category.id,
                    category_name=category.name,
                    aspect=aspect,
                    source_hash=item.embedding_source_hash,
                    generation=category.embedding_generation,
                    model_name=item.embedding_model_name,
                    dimension=item.embedding_dimension,
                )
            )
        domain_categories = tuple(
            BidDeviceCategoryCandidate(
                category_id=category.id,
                category_name=category.name,
                keywords=tuple(category.keywords),
                search_boost_terms=tuple(category.search_boost_terms),
                semantics=features_by_category[category.id],
            )
            for category in categories
        )
        domain_device = self._to_device(device, len(fact_models))
        domain_facts = tuple(self._to_fact(item) for item in fact_models)
        domain_vectors = tuple(vectors)
        return BidDeviceCategoryWorkItem(
            analysis=self._to_analysis(analysis),
            device=domain_device,
            facts=domain_facts,
            categories=domain_categories,
            category_vectors=domain_vectors,
            device_input_fingerprint=build_device_input_fingerprint(
                domain_device, domain_facts
            ),
            taxonomy_fingerprint=build_device_category_taxonomy_fingerprint(
                domain_categories, domain_vectors
            ),
            claimed_at=timestamp,
        )

    async def _require_current_snapshot(
        self,
        work_item: BidDeviceCategoryWorkItem,
        analysis: BidDeviceCategoryClassificationAnalysisModel,
        timestamp: datetime,
    ) -> None:
        current = await self._load_work_snapshot(analysis, timestamp)
        if (
            current is None
            or current.device_input_fingerprint
            != work_item.device_input_fingerprint
            or current.taxonomy_fingerprint != work_item.taxonomy_fingerprint
        ):
            raise BidDeviceCategoryClassificationConflictError(
                "Device classification input snapshot changed"
            )

    async def _get_locked_analysis(
        self,
        analysis_id: UUID,
    ) -> BidDeviceCategoryClassificationAnalysisModel:
        model = await self._session.scalar(
            select(BidDeviceCategoryClassificationAnalysisModel)
            .where(BidDeviceCategoryClassificationAnalysisModel.id == analysis_id)
            .with_for_update()
        )
        if model is None:
            raise BidDeviceCategoryClassificationConflictError(
                "Device classification analysis does not exist"
            )
        return model

    async def _get_valid_category(self, category_id: UUID | None) -> ProductCategoryModel:
        if category_id is None:
            raise InvalidBidDeviceCategoryReviewError("Category is required")
        model = await self._session.scalar(
            select(ProductCategoryModel).where(
                ProductCategoryModel.id == category_id,
                ProductCategoryModel.name.in_(CLASSIFICATION_CATEGORY_NAMES),
                ProductCategoryModel.status == CategoryStatus.DONE.value,
            )
        )
        if model is None:
            raise InvalidBidDeviceCategoryReviewError(
                "Selected category is not an active device category"
            )
        return model

    @staticmethod
    def _require_claim(
        model: BidDeviceCategoryClassificationAnalysisModel,
        work_item: BidDeviceCategoryWorkItem,
        worker_id: str,
    ) -> None:
        if (
            model.status != BidDeviceCategoryClassificationStatus.RUNNING.value
            or model.generation != work_item.analysis.generation
            or model.lease_owner != worker_id
        ):
            raise BidDeviceCategoryClassificationConflictError(
                "Device classification claim is stale or lost"
            )

    def _validate_lease(self, worker_id: str, lease_until: datetime) -> str:
        normalized = self._validate_worker_id(worker_id)
        if lease_until.tzinfo is None or lease_until <= self._now():
            raise ValueError(
                "device classification lease deadline must be a future aware datetime"
            )
        return normalized

    @staticmethod
    def _validate_worker_id(worker_id: str) -> str:
        normalized = worker_id.strip()
        if not normalized or len(normalized) > EMBEDDING_LEASE_OWNER_MAX_LENGTH:
            raise ValueError("device classification worker id is invalid")
        return normalized

    @staticmethod
    def _to_analysis(
        model: BidDeviceCategoryClassificationAnalysisModel,
    ) -> BidDeviceCategoryAnalysis:
        return BidDeviceCategoryAnalysis(
            id=model.id,
            device_id=model.device_id,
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
            generation=model.generation,
            run_count=model.run_count,
            attempt_count=model.attempt_count,
            lease_owner=model.lease_owner,
            lease_until=model.lease_until,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    @staticmethod
    def _to_run(model: BidDeviceCategoryClassificationRunModel) -> BidDeviceCategoryRun:
        return BidDeviceCategoryRun(
            id=model.id,
            analysis_id=model.analysis_id,
            run_number=model.run_number,
            device_input_fingerprint=model.device_input_fingerprint,
            taxonomy_fingerprint=model.taxonomy_fingerprint,
            data=BidDeviceCategoryMachineRunData.model_validate(model.run_data),
            created_at=model.created_at,
        )

    @staticmethod
    def _to_review(model: BidDeviceCategoryHumanReviewModel) -> BidDeviceCategoryHumanReview:
        return BidDeviceCategoryHumanReview(
            id=model.id,
            analysis_id=model.analysis_id,
            run_id=model.run_id,
            analysis_version=model.analysis_version,
            decision=model.decision,
            category_id=model.category_id,
            created_at=model.created_at,
        )

    @staticmethod
    def _load_refs(values: list[dict[str, object]]) -> tuple[TenderSourceReference, ...]:
        return tuple(TenderSourceReference.model_validate(value) for value in values)

    @classmethod
    def _to_device(cls, model: TenderDeviceModel, fact_count: int) -> TenderDevice:
        return TenderDevice(
            id=model.id,
            extraction_id=model.extraction_id,
            name=model.name,
            sequence_no=model.sequence_no,
            source_refs=cls._load_refs(model.source_refs),
            fact_count=fact_count,
        )

    @classmethod
    def _to_fact(cls, model: TenderDeviceFactModel) -> TenderDeviceFact:
        return TenderDeviceFact(
            id=model.id,
            device_id=model.device_id,
            sequence_no=model.sequence_no,
            kind=BidDeviceFactKind(model.kind),
            key_text=model.key_text,
            value_text=model.value_text,
            statement_text=model.statement_text,
            fact_status=BidDeviceFactStatus(model.fact_status),
            extraction_path=BidDeviceExtractionPath(model.extraction_path),
            source_refs=cls._load_refs(model.source_refs),
        )
