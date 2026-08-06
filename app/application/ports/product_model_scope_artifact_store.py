from __future__ import annotations

from typing import BinaryIO, Protocol, runtime_checkable
from uuid import UUID

from app.domain.document_ir import DocumentIR
from app.domain.product_model_scope import ScopedDocumentIR


@runtime_checkable
class ProductModelScopeArtifactStore(Protocol):
    """读取原始 DocumentIR 并保存、下载逐块型号范围派生产物。"""

    async def load_document_ir(self, object_key: str) -> DocumentIR: ...

    async def save_scoped_document(
        self,
        *,
        document_id: UUID,
        attempt_number: int,
        document: ScopedDocumentIR,
    ) -> str: ...

    async def open_result(self, object_key: str) -> BinaryIO: ...
