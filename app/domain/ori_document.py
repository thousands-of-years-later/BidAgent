from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class DocumentFormat(StrEnum):
    """产品文档接入边界允许的源文件格式。"""

    PDF = "PDF"
    DOCX = "DOCX"


@dataclass(frozen=True, slots=True)
class OriDocument:
    """产品文档源文件某个版本的不可变元数据。"""

    id: UUID
    file_name: str
    file_format: DocumentFormat
    file_hash: str
    version: int
    upload_date: datetime
    page_count: int | None
    object_key: str
