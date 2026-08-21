from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.ports.document_parser import ParsedDocumentArtifacts
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
    TenderTopLevelSection,
)
from app.infrastructure.db.models.bid_document_section import (
    BidDocumentSectionAnalysisModel,
)
from app.shared.exceptions import PersistenceError


INITIAL_ANALYSIS_VERSION = 1
INITIAL_ATTEMPT_COUNT = 0
RECLAIMABLE_STATUSES = tuple(
    status.value
    for status in (
        BidDocumentSectionAnalysisStatus.QUEUED,
        BidDocumentSectionAnalysisStatus.PARSING,
        BidDocumentSectionAnalysisStatus.SELECTING,
    )
)


class SqlAlchemyBidDocumentSectionAnalysisRepository:
    """使用短事务、唯一任务与租约持久化招标章节分析。"""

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

    async def create_or_get(self, document_id: UUID) -> BidDocumentSectionAnalysis:
        timestamp = self._now()
        statement = (
            insert(BidDocumentSectionAnalysisModel)
            .values(
                id=self._new_id(),
                document_id=document_id,
                status=BidDocumentSectionAnalysisStatus.QUEUED.value,
                candidates=[],
                version=INITIAL_ANALYSIS_VERSION,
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
                    select(BidDocumentSectionAnalysisModel).where(
                        BidDocumentSectionAnalysisModel.document_id == document_id
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid section analysis creation failed") from error
        if model is None:
            raise PersistenceError("Bid section analysis was not created")
        return self._to_domain(model)

    async def get_by_id(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis | None:
        return await self._get_one(BidDocumentSectionAnalysisModel.id == analysis_id)

    async def get_by_document_id(
        self,
        document_id: UUID,
    ) -> BidDocumentSectionAnalysis | None:
        return await self._get_one(
            BidDocumentSectionAnalysisModel.document_id == document_id
        )

    async def set_status(
        self,
        analysis_id: UUID,
        status: BidDocumentSectionAnalysisStatus,
    ) -> BidDocumentSectionAnalysis:
        return await self._mutate(
            analysis_id,
            status=status.value,
            selected_section_identifier=None,
            failure_stage=None,
            error_code=None,
        )

    async def save_parse_artifacts(
        self,
        analysis_id: UUID,
        artifacts: ParsedDocumentArtifacts,
    ) -> BidDocumentSectionAnalysis:
        return await self._mutate(
            analysis_id,
            page_count=artifacts.document_ir.page_count,
            middle_json_object_key=artifacts.middle_json_object_key,
            content_list_object_key=artifacts.content_list_object_key,
            document_ir_object_key=artifacts.document_ir_object_key,
        )

    async def save_candidates(
        self,
        analysis_id: UUID,
        candidates: tuple[TenderTopLevelSection, ...],
    ) -> BidDocumentSectionAnalysis:
        return await self._mutate(
            analysis_id,
            candidates=[candidate.model_dump(mode="json") for candidate in candidates],
        )

    async def complete(
        self,
        analysis_id: UUID,
        section_identifier: str,
        *,
        model_name: str,
        prompt_version: str,
    ) -> BidDocumentSectionAnalysis:
        normalized_identifier = section_identifier.strip()
        if not normalized_identifier:
            raise ValueError("section_identifier must not be blank")
        return await self._mutate(
            analysis_id,
            status=BidDocumentSectionAnalysisStatus.COMPLETED.value,
            selected_section_identifier=normalized_identifier,
            llm_model_name=model_name,
            prompt_version=prompt_version,
            failure_stage=None,
            error_code=None,
            lease_owner=None,
            lease_until=None,
        )

    async def require_human_review(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis:
        return await self._mutate(
            analysis_id,
            status=BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW.value,
            selected_section_identifier=None,
            failure_stage=None,
            error_code=None,
            lease_owner=None,
            lease_until=None,
        )

    async def retry_failed(
        self,
        analysis_id: UUID,
    ) -> BidDocumentSectionAnalysis:
        statement = (
            update(BidDocumentSectionAnalysisModel)
            .where(
                BidDocumentSectionAnalysisModel.id == analysis_id,
                BidDocumentSectionAnalysisModel.status
                == BidDocumentSectionAnalysisStatus.FAILED.value,
            )
            .values(
                status=BidDocumentSectionAnalysisStatus.QUEUED.value,
                selected_section_identifier=None,
                candidates=[],
                page_count=None,
                middle_json_object_key=None,
                content_list_object_key=None,
                document_ir_object_key=None,
                llm_model_name=None,
                prompt_version=None,
                failure_stage=None,
                error_code=None,
                lease_owner=None,
                lease_until=None,
                version=BidDocumentSectionAnalysisModel.version + 1,
                updated_at=self._now(),
            )
            .returning(BidDocumentSectionAnalysisModel)
        )
        return await self._execute_returning(
            statement,
            "Bid section analysis is not FAILED",
        )

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> BidDocumentSectionAnalysis | None:
        timestamp = self._now()
        claimable = and_(
            BidDocumentSectionAnalysisModel.status.in_(RECLAIMABLE_STATUSES),
            or_(
                BidDocumentSectionAnalysisModel.lease_until.is_(None),
                BidDocumentSectionAnalysisModel.lease_until < timestamp,
            ),
        )
        candidate = (
            select(BidDocumentSectionAnalysisModel.id)
            .where(claimable)
            .order_by(BidDocumentSectionAnalysisModel.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
            .scalar_subquery()
        )
        statement = (
            update(BidDocumentSectionAnalysisModel)
            .where(BidDocumentSectionAnalysisModel.id == candidate)
            .values(
                lease_owner=worker_id,
                lease_until=lease_until,
                attempt_count=BidDocumentSectionAnalysisModel.attempt_count + 1,
                updated_at=timestamp,
                version=BidDocumentSectionAnalysisModel.version + 1,
            )
            .returning(BidDocumentSectionAnalysisModel)
        )
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid section analysis claim failed") from error
        return self._to_domain(model) if model is not None else None

    async def renew_lease(
        self,
        analysis_id: UUID,
        worker_id: str,
        lease_until: datetime,
    ) -> bool:
        statement = (
            update(BidDocumentSectionAnalysisModel)
            .where(
                BidDocumentSectionAnalysisModel.id == analysis_id,
                BidDocumentSectionAnalysisModel.lease_owner == worker_id,
                BidDocumentSectionAnalysisModel.status.in_(RECLAIMABLE_STATUSES),
            )
            .values(lease_until=lease_until, updated_at=self._now())
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid section analysis lease renewal failed") from error
        return result.rowcount == 1

    async def mark_failed(
        self,
        analysis_id: UUID,
        stage: BidDocumentSectionFailureStage,
        error_code: str,
    ) -> None:
        await self._mutate(
            analysis_id,
            status=BidDocumentSectionAnalysisStatus.FAILED.value,
            selected_section_identifier=None,
            failure_stage=stage.value,
            error_code=error_code,
            lease_owner=None,
            lease_until=None,
        )

    async def _get_one(self, condition: object) -> BidDocumentSectionAnalysis | None:
        try:
            async with self._transaction():
                model = await self._session.scalar(
                    select(BidDocumentSectionAnalysisModel).where(condition)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Bid section analysis lookup failed") from error
        return self._to_domain(model) if model is not None else None

    async def _mutate(
        self,
        analysis_id: UUID,
        **values: object,
    ) -> BidDocumentSectionAnalysis:
        values.update(
            version=BidDocumentSectionAnalysisModel.version + 1,
            updated_at=self._now(),
        )
        statement = (
            update(BidDocumentSectionAnalysisModel)
            .where(BidDocumentSectionAnalysisModel.id == analysis_id)
            .values(**values)
            .returning(BidDocumentSectionAnalysisModel)
        )
        return await self._execute_returning(
            statement,
            "Bid section analysis does not exist",
        )

    async def _execute_returning(
        self,
        statement: object,
        missing_message: str,
    ) -> BidDocumentSectionAnalysis:
        try:
            async with self._transaction():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid section analysis update failed") from error
        if model is None:
            raise PersistenceError(missing_message)
        return self._to_domain(model)

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[None]:
        """上传锁已持有事务时复用它，其余调用建立独立短事务。"""
        if self._session.in_transaction():
            yield
            return
        async with self._session.begin():
            yield

    @staticmethod
    def _to_domain(model: BidDocumentSectionAnalysisModel) -> BidDocumentSectionAnalysis:
        return BidDocumentSectionAnalysis(
            id=model.id,
            document_id=model.document_id,
            status=BidDocumentSectionAnalysisStatus(model.status),
            selected_section_identifier=model.selected_section_identifier,
            candidates=tuple(
                TenderTopLevelSection.model_validate(candidate)
                for candidate in model.candidates
            ),
            page_count=model.page_count,
            middle_json_object_key=model.middle_json_object_key,
            content_list_object_key=model.content_list_object_key,
            document_ir_object_key=model.document_ir_object_key,
            llm_model_name=model.llm_model_name,
            prompt_version=model.prompt_version,
            failure_stage=(
                BidDocumentSectionFailureStage(model.failure_stage)
                if model.failure_stage is not None
                else None
            ),
            error_code=model.error_code,
            version=model.version,
            attempt_count=model.attempt_count,
            lease_owner=model.lease_owner,
            lease_until=model.lease_until,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

