from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.ori_document import DocumentFormat, OriDocument
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.shared.exceptions import PersistenceError


POSTGRES_ADVISORY_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(:file_name))"


class SqlAlchemyOriDocumentRepository:
    """使用单文档版本分配锁的 PostgreSQL 仓储。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def lock_document_name(self, file_name: str) -> AsyncIterator[None]:
        try:
            async with self._session.begin():
                # PostgreSQL 会在提交或回滚时自动释放此事务级咨询锁。
                await self._session.execute(
                    text(POSTGRES_ADVISORY_LOCK_SQL), {"file_name": file_name}
                )
                yield
        except SQLAlchemyError as error:
            raise PersistenceError("Product document metadata operation failed") from error

    async def get_by_file_name_and_hash(
        self, file_name: str, file_hash: str
    ) -> OriDocument | None:
        statement = select(OriDocumentModel).where(
            OriDocumentModel.file_name == file_name,
            OriDocumentModel.file_hash == file_hash,
        )
        try:
            model = (await self._session.scalars(statement)).first()
        except SQLAlchemyError as error:
            raise PersistenceError("Product document lookup failed") from error
        return self._to_domain(model) if model is not None else None

    async def get_latest_version(self, file_name: str) -> int | None:
        statement = select(func.max(OriDocumentModel.version)).where(
            OriDocumentModel.file_name == file_name
        )
        try:
            return (await self._session.scalar(statement))
        except SQLAlchemyError as error:
            raise PersistenceError("Product document version lookup failed") from error

    async def add(self, document: OriDocument) -> OriDocument:
        model = OriDocumentModel(
            id=document.id,
            file_name=document.file_name,
            file_format=document.file_format.value,
            file_hash=document.file_hash,
            version=document.version,
            upload_date=document.upload_date,
            page_count=document.page_count,
            object_key=document.object_key,
        )
        try:
            self._session.add(model)
            await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product document metadata save failed") from error
        return self._to_domain(model)

    async def get_by_id(self, document_id: UUID) -> OriDocument | None:
        statement = select(OriDocumentModel).where(OriDocumentModel.id == document_id)
        try:
            async with self._session.begin():
                model = await self._session.scalar(statement)
        except SQLAlchemyError as error:
            raise PersistenceError("Product document lookup by id failed") from error
        return self._to_domain(model) if model is not None else None

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> None:
        statement = (
            update(OriDocumentModel)
            .where(OriDocumentModel.id == document_id)
            .values(page_count=page_count)
        )
        try:
            async with self._session.begin():
                result = await self._session.execute(statement)
                if result.rowcount != 1:
                    raise PersistenceError("Product document does not exist")
        except SQLAlchemyError as error:
            raise PersistenceError("Product document page count update failed") from error

    @staticmethod
    def _to_domain(model: OriDocumentModel) -> OriDocument:
        return OriDocument(
            id=model.id,
            file_name=model.file_name,
            file_format=DocumentFormat(model.file_format),
            file_hash=model.file_hash,
            version=model.version,
            upload_date=model.upload_date,
            page_count=model.page_count,
            object_key=model.object_key,
        )
