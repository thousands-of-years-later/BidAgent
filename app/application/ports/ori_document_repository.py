from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.ori_document import OriDocument


@runtime_checkable
class OriDocumentRepository(Protocol):
    """原始产品文档元数据的持久化端口。"""

    def lock_document_name(self, file_name: str) -> AbstractAsyncContextManager[None]:
        """串行化同一逻辑文档名称的版本分配。"""

    async def get_by_file_name_and_hash(
        self, file_name: str, file_hash: str
    ) -> OriDocument | None:
        """返回已存在的幂等上传记录；不存在时返回空。"""

    async def get_latest_version(self, file_name: str) -> int | None:
        """返回该逻辑文档已持久化的最高版本。"""

    async def add(self, document: OriDocument) -> OriDocument:
        """在当前事务内持久化元数据。"""

    async def get_by_id(self, document_id: UUID) -> OriDocument | None:
        """按内部文档版本 ID 查询源文档。"""

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> None:
        """在存在可靠渲染分页时回填页数，否则清空不可信旧值。"""
