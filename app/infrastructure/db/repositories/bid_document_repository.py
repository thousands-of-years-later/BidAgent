from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.ori_document import DocumentFormat
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.shared.exceptions import PersistenceError


POSTGRES_ADVISORY_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(:lock_key))"
BID_DOCUMENT_LOCK_NAMESPACE = "bid-document"


class SqlAlchemyBidDocumentRepository:
    """使用独立命名空间咨询锁维护投标输入文档版本。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def lock_document_name(self, file_name: str) -> AsyncIterator[None]:
        lock_key = f"{BID_DOCUMENT_LOCK_NAMESPACE}:{file_name}"
        try:
            async with self._session.begin():
                await self._session.execute(
                    text(POSTGRES_ADVISORY_LOCK_SQL),
                    {"lock_key": lock_key},
                )
                yield
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document metadata operation failed") from error

    async def get_by_file_name_and_hash(
        self,
        file_name: str,
        file_hash: str,
    ) -> BidDocument | None:
        statement = select(BidDocumentModel).where(
            BidDocumentModel.file_name == file_name,
            BidDocumentModel.file_hash == file_hash,
        )
        try:
            model = (await self._session.scalars(statement)).first()
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document lookup failed") from error
        return self._to_domain(model) if model is not None else None

    async def get_latest_version(self, file_name: str) -> int | None:
        statement = select(func.max(BidDocumentModel.version)).where(
            BidDocumentModel.file_name == file_name
        )
        try:
            return await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document version lookup failed") from error

    async def get_by_id(self, document_id: UUID) -> BidDocument | None:
        statement = select(BidDocumentModel).where(BidDocumentModel.id == document_id)
        try:
            async with self._transaction():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document lookup failed") from error
        return self._to_domain(model) if model is not None else None

    async def add(self, document: BidDocument) -> BidDocument:
        model = BidDocumentModel(
            id=document.id,
            file_name=document.file_name,
            file_format=document.file_format.value,
            file_hash=document.file_hash,
            version=document.version,
            upload_date=document.upload_date,
            page_count=document.page_count,
            object_key=document.object_key,
            document_type=(
                document.document_type.value
                if document.document_type is not None
                else None
            ),
        )
        try:
            self._session.add(model)
            await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document metadata save failed") from error
        return self._to_domain(model)

    async def set_document_type(
        self,
        document_id: UUID,
        document_type: BidDocumentType,
    ) -> BidDocument:
        # 只允许从历史 NULL 补填为确定枚举，避免未来其他流程已经写入的类型
        # 被一次迟到的幂等上传静默覆盖。文件名 advisory lock 保证同名请求串行。
        statement = (
            update(BidDocumentModel)
            .where(
                BidDocumentModel.id == document_id,
                BidDocumentModel.document_type.is_(None),
            )
            .values(document_type=document_type.value)
            .returning(BidDocumentModel)
        )
        try:
            model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document type backfill failed") from error
        if model is None:
            raise PersistenceError("Bid document type backfill target was not found")
        return self._to_domain(model)

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> BidDocument:
        statement = (
            update(BidDocumentModel)
            .where(BidDocumentModel.id == document_id)
            .values(page_count=page_count)
            .returning(BidDocumentModel)
        )
        try:
            async with self._transaction():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Bid document page count update failed") from error
        if model is None:
            raise PersistenceError("Bid document page count target was not found")
        return self._to_domain(model)

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[None]:
        """上传锁内复用事务，后台查询和更新使用独立短事务。"""
        if self._session.in_transaction():
            yield
            return
        async with self._session.begin():
            yield

    @staticmethod
    def _to_domain(model: BidDocumentModel) -> BidDocument:
        return BidDocument(
            id=model.id,
            file_name=model.file_name,
            file_format=DocumentFormat(model.file_format),
            file_hash=model.file_hash,
            version=model.version,
            upload_date=model.upload_date,
            page_count=model.page_count,
            object_key=model.object_key,
            document_type=(
                BidDocumentType(model.document_type)
                if model.document_type is not None
                else None
            ),
        )
