from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.domain.bid_document import BidDocument, BidDocumentType


@runtime_checkable
class BidDocumentRepository(Protocol):
    """招标文件与器械参数文件统一元数据的持久化端口。"""

    def lock_document_name(self, file_name: str) -> AbstractAsyncContextManager[None]:
        """串行化同一文件名下的版本分配。"""

    async def get_by_file_name_and_hash(
        self,
        file_name: str,
        file_hash: str,
    ) -> BidDocument | None:
        """查询同名同内容的幂等上传记录。"""

    async def get_latest_version(self, file_name: str) -> int | None:
        """查询统一文件名版本序列中的最高版本。"""

    async def get_by_id(self, document_id: UUID) -> BidDocument | None:
        """按主键读取解析流程所需的源文档。"""

    async def add(self, document: BidDocument) -> BidDocument:
        """在当前文件名锁事务中持久化一个新版本。"""

    async def set_document_type(
        self,
        document_id: UUID,
        document_type: BidDocumentType,
    ) -> BidDocument:
        """在当前文件名锁事务中补填一条历史记录的空类型。"""

    async def update_page_count(
        self,
        document_id: UUID,
        page_count: int | None,
    ) -> BidDocument:
        """保存解析器确认的物理页数；DOCX 保持为空。"""
