from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.ori_document import DocumentFormat


class BidDocumentType(StrEnum):
    """后续解析可为投标输入文档确定的业务类型。"""

    TENDER_DOCUMENT = "TENDER_DOCUMENT"
    DEVICE_PARAMETER_DOCUMENT = "DEVICE_PARAMETER_DOCUMENT"


@dataclass(frozen=True, slots=True)
class BidDocument:
    """招标文件或器械参数文件的一个不可变源文件版本。"""

    id: UUID
    file_name: str
    file_format: DocumentFormat
    file_hash: str
    version: int
    upload_date: datetime
    page_count: int | None
    object_key: str
    # 本期没有解析器，上传不能凭文件名猜测业务类型；后续只允许回填两种枚举值。
    document_type: BidDocumentType | None
