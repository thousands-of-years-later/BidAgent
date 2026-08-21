from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from app.domain.ori_document import DocumentFormat


class BidDocumentType(StrEnum):
    """由用户在上传投标输入文档时指定的业务类型。"""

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
    # 仅兼容用户指定类型契约上线前保存的历史空值；所有新上传都必须有类型。
    document_type: BidDocumentType | None
