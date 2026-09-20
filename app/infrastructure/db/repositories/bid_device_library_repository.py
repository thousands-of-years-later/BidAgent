from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.ports.bid_device_library_repository import TenderDeviceBundle
from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.bid_document import BidDocumentType
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
    normalize_device_name,
)
from app.domain.bid_document_section import BidDocumentSectionAnalysisStatus
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
    TenderDeviceFactModel,
    TenderDeviceModel,
)
from app.infrastructure.db.models.bid_document_section import BidDocumentSectionAnalysisModel
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.infrastructure.db.repositories.bid_device_category_classification_repository import (
    ensure_bid_device_category_analysis_locked,
)
from app.shared.exceptions import PersistenceError


INITIAL_VERSION = 1
INITIAL_GENERATION = 1
INITIAL_ATTEMPT_COUNT = 0


class SqlAlchemyBidDeviceLibraryRepository:
    """以租约、generation 和原子子记录替换持久化设备信息库。"""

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
        document_id: UUID,
        document_type: BidDocumentType,
    ) -> BidDeviceLibraryExtraction:
        timestamp = self._now()
        statement = (
            insert(BidDeviceLibraryExtractionModel)
            .values(
                id=self._new_id(),
                document_id=document_id,
                status=self._initial_status(document_type).value,
                prompt_versions={},
                review_issues=[],
                version=INITIAL_VERSION,
                generation=INITIAL_GENERATION,
                attempt_count=INITIAL_ATTEMPT_COUNT,
                created_at=timestamp,
                updated_at=timestamp,
            )
            .on_conflict_do_nothing(index_elements=["document_id"])
        )
        try:
            async with self._transaction():
                await self._session.execute(statement)
                model = await self._session.scalar(
                    select(BidDeviceLibraryExtractionModel).where(
                        BidDeviceLibraryExtractionModel.document_id == document_id
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device library creation failed") from error
        if model is None:
            raise PersistenceError("Bid device library creation returned no row")
        return self._to_extraction(model)

    async def get_by_id(self, extraction_id: UUID) -> BidDeviceLibraryExtraction | None:
        return await self._get_one(BidDeviceLibraryExtractionModel.id == extraction_id)

    async def get_by_document_id(self, document_id: UUID) -> BidDeviceLibraryExtraction | None:
        return await self._get_one(BidDeviceLibraryExtractionModel.document_id == document_id)

    async def list_devices(
        self, extraction_id: UUID, offset: int, limit: int
    ) -> tuple[int, tuple[TenderDevice, ...]]:
        if offset < 0 or limit <= 0:
            raise ValueError("pagination values are invalid")
        fact_count = (
            select(func.count(TenderDeviceFactModel.id))
            .where(TenderDeviceFactModel.device_id == TenderDeviceModel.id)
            .correlate(TenderDeviceModel)
            .scalar_subquery()
        )
        try:
            async with self._transaction():
                total = int(
                    await self._session.scalar(
                        select(func.count(TenderDeviceModel.id)).where(
                            TenderDeviceModel.extraction_id == extraction_id
                        )
                    )
                    or 0
                )
                rows = (
                    await self._session.execute(
                        select(TenderDeviceModel, fact_count.label("fact_count"))
                        .where(TenderDeviceModel.extraction_id == extraction_id)
                        .order_by(TenderDeviceModel.sequence_no)
                        .offset(offset)
                        .limit(limit)
                    )
                ).all()
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device listing failed") from error
        return total, tuple(self._to_device(model, count) for model, count in rows)

    async def list_facts(
        self,
        extraction_id: UUID,
        device_id: UUID,
        offset: int,
        limit: int,
    ) -> tuple[int, tuple[TenderDeviceFact, ...]]:
        if offset < 0 or limit <= 0:
            raise ValueError("pagination values are invalid")
        try:
            async with self._transaction():
                total = int(
                    await self._session.scalar(
                        select(func.count(TenderDeviceFactModel.id))
                        .join(
                            TenderDeviceModel,
                            TenderDeviceModel.id == TenderDeviceFactModel.device_id,
                        )
                        .where(
                            TenderDeviceFactModel.device_id == device_id,
                            TenderDeviceModel.extraction_id == extraction_id,
                        )
                    )
                    or 0
                )
                models = (
                    await self._session.scalars(
                        select(TenderDeviceFactModel)
                        .join(
                            TenderDeviceModel,
                            TenderDeviceModel.id == TenderDeviceFactModel.device_id,
                        )
                        .where(
                            TenderDeviceFactModel.device_id == device_id,
                            TenderDeviceModel.extraction_id == extraction_id,
                        )
                        .order_by(TenderDeviceFactModel.sequence_no)
                        .offset(offset)
                        .limit(limit)
                    )
                ).all()
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device fact listing failed") from error
        return total, tuple(self._to_fact(model) for model in models)

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
        document_type: BidDocumentType,
    ) -> BidDeviceLibraryExtraction | None:
        timestamp = self._now()
        initial_status = self._initial_status(document_type)
        candidate_query = (
            select(BidDeviceLibraryExtractionModel.id)
            .join(
                BidDocumentModel,
                BidDocumentModel.id == BidDeviceLibraryExtractionModel.document_id,
            )
            .where(
                BidDocumentModel.document_type == document_type.value,
                or_(
                    BidDeviceLibraryExtractionModel.status
                    == initial_status.value,
                    and_(
                        BidDeviceLibraryExtractionModel.status
                        == BidDeviceLibraryStatus.EXTRACTING.value,
                        BidDeviceLibraryExtractionModel.lease_until < timestamp,
                    ),
                ),
            )
        )
        if document_type is BidDocumentType.TENDER_DOCUMENT:
            # PostgreSQL 禁止对外连接的可空侧使用 FOR UPDATE。招标
            # 任务本来就必须存在已完成章节，因此在此使用内连接；
            # 设备参数任务则完全不连接章节表。
            candidate_query = candidate_query.join(
                BidDocumentSectionAnalysisModel,
                BidDocumentSectionAnalysisModel.document_id
                == BidDeviceLibraryExtractionModel.document_id,
            ).where(
                BidDocumentSectionAnalysisModel.status
                == BidDocumentSectionAnalysisStatus.COMPLETED.value,
            )
        candidate = (
            candidate_query.order_by(BidDeviceLibraryExtractionModel.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
            .scalar_subquery()
        )
        statement = (
            update(BidDeviceLibraryExtractionModel)
            .where(BidDeviceLibraryExtractionModel.id == candidate)
            .values(
                status=BidDeviceLibraryStatus.EXTRACTING.value,
                lease_owner=worker_id,
                lease_until=lease_until,
                attempt_count=BidDeviceLibraryExtractionModel.attempt_count + 1,
                generation=BidDeviceLibraryExtractionModel.generation + 1,
                version=BidDeviceLibraryExtractionModel.version + 1,
                updated_at=timestamp,
            )
            .returning(BidDeviceLibraryExtractionModel)
        )
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device library claim failed") from error
        return self._to_extraction(model) if model is not None else None

    async def save_parse_artifacts(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        artifacts: ParsedDocumentArtifacts,
    ) -> BidDeviceLibraryExtraction:
        """只允许当前租约持有者登记已经写入对象存储的解析产物。"""
        statement = (
            update(BidDeviceLibraryExtractionModel)
            .where(
                BidDeviceLibraryExtractionModel.id == extraction_id,
                BidDeviceLibraryExtractionModel.status
                == BidDeviceLibraryStatus.EXTRACTING.value,
                BidDeviceLibraryExtractionModel.lease_owner == worker_id,
                BidDeviceLibraryExtractionModel.generation == generation,
            )
            .values(
                middle_json_object_key=artifacts.middle_json_object_key,
                content_list_object_key=artifacts.content_list_object_key,
                document_ir_object_key=artifacts.document_ir_object_key,
                version=BidDeviceLibraryExtractionModel.version + 1,
                updated_at=self._now(),
            )
            .returning(BidDeviceLibraryExtractionModel)
        )
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device parse artifact save failed") from error
        if model is None:
            raise PersistenceError("Stale bid device worker cannot save parse artifacts")
        return self._to_extraction(model)

    async def renew_lease(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool:
        statement = (
            update(BidDeviceLibraryExtractionModel)
            .where(
                BidDeviceLibraryExtractionModel.id == extraction_id,
                BidDeviceLibraryExtractionModel.status == BidDeviceLibraryStatus.EXTRACTING.value,
                BidDeviceLibraryExtractionModel.lease_owner == worker_id,
                BidDeviceLibraryExtractionModel.generation == generation,
            )
            .values(lease_until=lease_until, updated_at=self._now())
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device lease renewal failed") from error
        return result.rowcount == 1

    async def finalize(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        *,
        status: BidDeviceLibraryStatus,
        extraction_path: BidDeviceExtractionPath,
        model_name: str,
        vision_model_name: str | None,
        prompt_versions: dict[str, str],
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction:
        if status not in {
            BidDeviceLibraryStatus.COMPLETED,
            BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
        }:
            raise ValueError("finalize requires a semantic terminal status")
        self._validate_final_payload(
            extraction_id,
            status,
            review_issues,
            devices,
        )
        timestamp = self._now()
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(BidDeviceLibraryExtractionModel)
                    .where(
                        BidDeviceLibraryExtractionModel.id == extraction_id,
                        BidDeviceLibraryExtractionModel.status == BidDeviceLibraryStatus.EXTRACTING.value,
                        BidDeviceLibraryExtractionModel.lease_owner == worker_id,
                        BidDeviceLibraryExtractionModel.generation == generation,
                    )
                    .with_for_update()
                )
                if model is None:
                    raise PersistenceError("Stale bid device library worker cannot finalize")
                await self._session.execute(
                    delete(TenderDeviceModel).where(
                        TenderDeviceModel.extraction_id == extraction_id
                    )
                )
                for bundle in devices:
                    self._session.add(
                        TenderDeviceModel(
                            id=bundle.device.id,
                            extraction_id=extraction_id,
                            name=bundle.device.name,
                            sequence_no=bundle.device.sequence_no,
                            source_refs=self._dump_refs(bundle.device.source_refs),
                            created_at=timestamp,
                            updated_at=timestamp,
                        )
                    )
                # 设备与事实模型没有 ORM relationship，不能依赖 Unit of Work 自行推断
                # 父子插入顺序；仍在同一事务内先落父表，避免事实外键先于设备执行。
                await self._session.flush()
                # 设备与分类任务在同一事务发布，避免形成可见但永远不会分类的设备。
                for bundle in devices:
                    await ensure_bid_device_category_analysis_locked(
                        self._session,
                        bundle.device.id,
                        timestamp,
                        new_id=self._new_id,
                    )
                for bundle in devices:
                    for fact in bundle.facts:
                        self._session.add(
                            TenderDeviceFactModel(
                                id=fact.id,
                                device_id=bundle.device.id,
                                sequence_no=fact.sequence_no,
                                kind=fact.kind.value,
                                key_text=fact.key_text,
                                value_text=fact.value_text,
                                statement_text=fact.statement_text,
                                fact_status=fact.fact_status.value,
                                extraction_path=fact.extraction_path.value,
                                source_refs=self._dump_refs(fact.source_refs),
                                created_at=timestamp,
                                updated_at=timestamp,
                            )
                        )
                model.status = status.value
                model.extraction_path = extraction_path.value
                model.llm_model_name = model_name
                model.vision_model_name = vision_model_name
                model.prompt_versions = prompt_versions
                model.review_issues = list(review_issues)
                model.failure_stage = None
                model.error_code = None
                model.lease_owner = None
                model.lease_until = None
                model.version += 1
                model.updated_at = timestamp
                await self._session.flush()
        except PersistenceError:
            raise
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device library finalization failed") from error
        return self._to_extraction(model)

    async def mark_failed(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        stage: BidDeviceLibraryFailureStage,
        error_code: str,
    ) -> None:
        statement = (
            update(BidDeviceLibraryExtractionModel)
            .where(
                BidDeviceLibraryExtractionModel.id == extraction_id,
                BidDeviceLibraryExtractionModel.status == BidDeviceLibraryStatus.EXTRACTING.value,
                BidDeviceLibraryExtractionModel.lease_owner == worker_id,
                BidDeviceLibraryExtractionModel.generation == generation,
            )
            .values(
                status=BidDeviceLibraryStatus.FAILED.value,
                failure_stage=stage.value,
                error_code=error_code,
                lease_owner=None,
                lease_until=None,
                version=BidDeviceLibraryExtractionModel.version + 1,
                updated_at=self._now(),
            )
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device library failure save failed") from error
        if result.rowcount != 1:
            raise PersistenceError("Stale bid device worker cannot mark failure")

    async def require_human_review(
        self,
        extraction_id: UUID,
        worker_id: str,
        generation: int,
        *,
        extraction_path: BidDeviceExtractionPath,
        model_name: str,
        vision_model_name: str | None,
        prompt_versions: dict[str, str],
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction:
        return await self.finalize(
            extraction_id,
            worker_id,
            generation,
            status=BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
            extraction_path=extraction_path,
            model_name=model_name,
            vision_model_name=vision_model_name,
            prompt_versions=prompt_versions,
            review_issues=review_issues,
            devices=devices,
        )

    async def retry_failed(self, extraction_id: UUID) -> BidDeviceLibraryExtraction:
        timestamp = self._now()
        try:
            async with self._transaction():
                row = (
                    await self._session.execute(
                    select(BidDeviceLibraryExtractionModel, BidDocumentModel.document_type)
                    .join(
                        BidDocumentModel,
                        BidDocumentModel.id
                        == BidDeviceLibraryExtractionModel.document_id,
                    )
                    .where(BidDeviceLibraryExtractionModel.id == extraction_id)
                    .with_for_update()
                    )
                ).one_or_none()
                current = row[0] if row is not None else None
                if (
                    current is None
                    or current.status != BidDeviceLibraryStatus.FAILED.value
                ):
                    raise PersistenceError("Bid device library is not FAILED")
                try:
                    document_type = BidDocumentType(row[1])
                except (TypeError, ValueError) as error:
                    raise PersistenceError("Bid device library document type is invalid") from error
                await self._session.execute(
                    delete(TenderDeviceModel).where(
                        TenderDeviceModel.extraction_id == extraction_id
                    )
                )
                model = await self._session.scalar(
                    update(BidDeviceLibraryExtractionModel)
                    .where(
                        BidDeviceLibraryExtractionModel.id == extraction_id,
                        BidDeviceLibraryExtractionModel.status == BidDeviceLibraryStatus.FAILED.value,
                    )
                    .values(
                        status=self._initial_status(document_type).value,
                        extraction_path=None,
                        llm_model_name=None,
                        vision_model_name=None,
                        prompt_versions={},
                        review_issues=[],
                        failure_stage=None,
                        error_code=None,
                        lease_owner=None,
                        lease_until=None,
                        generation=BidDeviceLibraryExtractionModel.generation + 1,
                        version=BidDeviceLibraryExtractionModel.version + 1,
                        updated_at=timestamp,
                    )
                    .returning(BidDeviceLibraryExtractionModel)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device library retry failed") from error
        if model is None:  # pragma: no cover - 行锁后状态不会在本事务内改变。
            raise PersistenceError("Bid device library retry lost its locked row")
        return self._to_extraction(model)

    async def _get_one(self, condition: object) -> BidDeviceLibraryExtraction | None:
        try:
            async with self._transaction():
                model = await self._session.scalar(
                    select(BidDeviceLibraryExtractionModel).where(condition)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid device library lookup failed") from error
        return self._to_extraction(model) if model is not None else None

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[None]:
        if self._session.in_transaction():
            yield
            return
        async with self._session.begin():
            yield

    @staticmethod
    def _dump_refs(refs: tuple[TenderSourceReference, ...]) -> list[dict[str, object]]:
        return [item.model_dump(mode="json") for item in refs]

    @staticmethod
    def _validate_final_payload(
        extraction_id: UUID,
        status: BidDeviceLibraryStatus,
        review_issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> None:
        """在短事务前拒绝不连续序号、跨任务引用和规范化同名设备。"""
        if status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW and not review_issues:
            raise ValueError("human review finalization requires review issues")
        if status is BidDeviceLibraryStatus.COMPLETED and review_issues:
            raise ValueError("completed finalization cannot retain review issues")
        expected_device_sequence = list(range(1, len(devices) + 1))
        actual_device_sequence = [bundle.device.sequence_no for bundle in devices]
        if actual_device_sequence != expected_device_sequence:
            raise ValueError("device sequence numbers must be consecutive")
        normalized_keys: set[str] = set()
        for bundle in devices:
            device = bundle.device
            if device.extraction_id != extraction_id:
                raise ValueError("device belongs to another extraction")
            # 规范化仅用于本次提交前的语义去重，不再作为冗余字段持久化。
            normalized_key = normalize_device_name(device.name)
            if normalized_key in normalized_keys:
                raise ValueError("device normalized names must be unique")
            normalized_keys.add(normalized_key)
            if [fact.sequence_no for fact in bundle.facts] != list(
                range(1, len(bundle.facts) + 1)
            ):
                raise ValueError("fact sequence numbers must be consecutive")
            if any(fact.device_id != device.id for fact in bundle.facts):
                raise ValueError("fact belongs to another device")

    @staticmethod
    def _load_refs(values: list[dict[str, object]]) -> tuple[TenderSourceReference, ...]:
        return tuple(TenderSourceReference.model_validate(item) for item in values)

    @classmethod
    def _to_extraction(cls, model: BidDeviceLibraryExtractionModel) -> BidDeviceLibraryExtraction:
        try:
            return BidDeviceLibraryExtraction(
                id=model.id,
                document_id=model.document_id,
                status=BidDeviceLibraryStatus(model.status),
                extraction_path=(BidDeviceExtractionPath(model.extraction_path) if model.extraction_path else None),
                llm_model_name=model.llm_model_name,
                vision_model_name=model.vision_model_name,
                middle_json_object_key=model.middle_json_object_key,
                content_list_object_key=model.content_list_object_key,
                document_ir_object_key=model.document_ir_object_key,
                prompt_versions=model.prompt_versions,
                review_issues=tuple(model.review_issues),
                failure_stage=(BidDeviceLibraryFailureStage(model.failure_stage) if model.failure_stage else None),
                error_code=model.error_code,
                version=model.version,
                generation=model.generation,
                attempt_count=model.attempt_count,
                lease_owner=model.lease_owner,
                lease_until=model.lease_until,
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
        except ValidationError as error:
            raise PersistenceError("Stored bid device library is invalid") from error

    @staticmethod
    def _initial_status(document_type: BidDocumentType) -> BidDeviceLibraryStatus:
        if document_type is BidDocumentType.TENDER_DOCUMENT:
            return BidDeviceLibraryStatus.WAITING_FOR_SECTION
        if document_type is BidDocumentType.DEVICE_PARAMETER_DOCUMENT:
            return BidDeviceLibraryStatus.QUEUED
        raise ValueError("unsupported bid document type")

    @classmethod
    def _to_device(cls, model: TenderDeviceModel, fact_count: int) -> TenderDevice:
        return TenderDevice(
            id=model.id,
            extraction_id=model.extraction_id,
            name=model.name,
            sequence_no=model.sequence_no,
            source_refs=cls._load_refs(model.source_refs),
            fact_count=int(fact_count),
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
