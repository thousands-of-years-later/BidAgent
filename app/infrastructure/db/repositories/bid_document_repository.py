from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select, text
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
