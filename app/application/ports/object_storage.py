from __future__ import annotations

from typing import Protocol, runtime_checkable

from starlette.datastructures import UploadFile


@runtime_checkable
class ObjectStorage(Protocol):
    """存储已通过校验的 PDF 对象。"""

    async def put_pdf(
        self,
        stream: UploadFile,
        content_length: int,
        file_hash: str,
    ) -> str:
        """存储 PDF 并返回稳定的对象键。"""
