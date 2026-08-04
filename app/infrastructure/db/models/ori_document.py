from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.db.base import Base
from app.domain.ori_document import DocumentFormat
from app.shared.constants import (
    DOCUMENT_FORMAT_MAX_LENGTH,
    MAX_FILE_NAME_LENGTH,
    OBJECT_KEY_MAX_LENGTH,
    SHA256_HEX_DIGEST_LENGTH,
)


SUPPORTED_DOCUMENT_FORMAT_SQL_VALUES = ", ".join(
    f"'{file_format.value}'" for file_format in DocumentFormat
)


class OriDocumentModel(Base):
    """原始产品文档版本的持久化表示。"""

    __tablename__ = "ori_documents"
    __table_args__ = (
        CheckConstraint(
            f"file_format IN ({SUPPORTED_DOCUMENT_FORMAT_SQL_VALUES})",
            name="ck_ori_documents_file_format_supported",
        ),
        CheckConstraint("version >= 1", name="ck_ori_documents_version_positive"),
        CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="ck_ori_documents_page_count_non_negative",
        ),
        UniqueConstraint("file_name", "version", name="uq_ori_documents_file_name_version"),
        Index("ix_ori_documents_file_name_hash", "file_name", "file_hash"),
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
