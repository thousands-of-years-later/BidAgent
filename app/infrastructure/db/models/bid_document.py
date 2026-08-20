from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.bid_document import BidDocumentType
from app.domain.ori_document import DocumentFormat
from app.infrastructure.db.base import Base
from app.shared.constants import (
    DOCUMENT_FORMAT_MAX_LENGTH,
    DOCUMENT_TYPE_MAX_LENGTH,
    MAX_FILE_NAME_LENGTH,
    OBJECT_KEY_MAX_LENGTH,
    SHA256_HEX_DIGEST_LENGTH,
)


SUPPORTED_DOCUMENT_FORMAT_SQL_VALUES = ", ".join(
    f"'{file_format.value}'" for file_format in DocumentFormat
)
SUPPORTED_BID_DOCUMENT_TYPE_SQL_VALUES = ", ".join(
    f"'{document_type.value}'" for document_type in BidDocumentType
)


class BidDocumentModel(Base):
    """待分类的招标文件或器械参数文件源版本。"""

    __tablename__ = "bid_documents"
    __table_args__ = (
        CheckConstraint(
            f"file_format IN ({SUPPORTED_DOCUMENT_FORMAT_SQL_VALUES})",
            name="ck_bid_documents_file_format_supported",
        ),
        CheckConstraint(
            "document_type IS NULL "
            f"OR document_type IN ({SUPPORTED_BID_DOCUMENT_TYPE_SQL_VALUES})",
            name="ck_bid_documents_document_type_supported",
        ),
        CheckConstraint("version >= 1", name="ck_bid_documents_version_positive"),
        CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="ck_bid_documents_page_count_non_negative",
        ),
        UniqueConstraint(
            "file_name",
            "version",
            name="uq_bid_documents_file_name_version",
        ),
        Index("ix_bid_documents_file_name_hash", "file_name", "file_hash"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    file_name: Mapped[str] = mapped_column(String(MAX_FILE_NAME_LENGTH), nullable=False)
    file_format: Mapped[str] = mapped_column(
        String(DOCUMENT_FORMAT_MAX_LENGTH), nullable=False
    )
    file_hash: Mapped[str] = mapped_column(String(SHA256_HEX_DIGEST_LENGTH), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    upload_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    object_key: Mapped[str] = mapped_column(String(OBJECT_KEY_MAX_LENGTH), nullable=False)
    document_type: Mapped[str | None] = mapped_column(
        String(DOCUMENT_TYPE_MAX_LENGTH), nullable=True
    )
