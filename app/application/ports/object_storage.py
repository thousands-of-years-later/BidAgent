from __future__ import annotations

from typing import BinaryIO, Protocol, runtime_checkable

from starlette.datastructures import UploadFile

from app.domain.ori_document import DocumentFormat
from app.shared.constants import OBJECT_KEY_PREFIX


@runtime_checkable
class ObjectStorage(Protocol):
    """存储源文档和派生 JSON 产物。"""

    async def put_document(
        self,
        stream: UploadFile,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
        object_key_prefix: str = OBJECT_KEY_PREFIX,
    ) -> str:
        """在受控前缀下存储源文档并返回带格式后缀的稳定对象键。"""

    async def download_to(self, object_key: str, destination: BinaryIO) -> None:
        """把对象流式下载到调用方管理的可写二进制流。"""

    async def put_json(self, object_key: str, payload: object) -> str:
        """以 UTF-8 JSON 保存派生文档产物并返回对象键。"""
