from __future__ import annotations

from typing import BinaryIO, Protocol, runtime_checkable

from app.domain.document_ir import DocumentIR


@runtime_checkable
class BidDocumentArtifactReader(Protocol):
    async def load_document_ir(self, object_key: str) -> DocumentIR: ...
    async def open_source(self, object_key: str) -> BinaryIO: ...

