"""创建招标文件与器械参数文件统一上传元数据表。

修订版本：20260820_22
基于版本：20260820_21
创建时间：2026-08-20
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260820_22"
down_revision: str | Sequence[str] | None = "20260820_21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TABLE_NAME = "bid_documents"
FILE_NAME_MAX_LENGTH = 255
DOCUMENT_FORMAT_MAX_LENGTH = 8
DOCUMENT_TYPE_MAX_LENGTH = 32
SHA256_HEX_DIGEST_LENGTH = 64
OBJECT_KEY_MAX_LENGTH = 512


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("file_name", sa.String(length=FILE_NAME_MAX_LENGTH), nullable=False),
        sa.Column(
            "file_format",
            sa.String(length=DOCUMENT_FORMAT_MAX_LENGTH),
            nullable=False,
        ),
        sa.Column(
            "file_hash",
            sa.String(length=SHA256_HEX_DIGEST_LENGTH),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("upload_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column(
            "object_key",
            sa.String(length=OBJECT_KEY_MAX_LENGTH),
            nullable=False,
        ),
        sa.Column(
            "document_type",
            sa.String(length=DOCUMENT_TYPE_MAX_LENGTH),
            nullable=True,
        ),
        sa.CheckConstraint(
            "file_format IN ('PDF', 'DOCX')",
            name="ck_bid_documents_file_format_supported",
        ),
        sa.CheckConstraint(
            "document_type IS NULL OR document_type IN "
            "('TENDER_DOCUMENT', 'DEVICE_PARAMETER_DOCUMENT')",
            name="ck_bid_documents_document_type_supported",
        ),
        sa.CheckConstraint(
            "version >= 1",
            name="ck_bid_documents_version_positive",
        ),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="ck_bid_documents_page_count_non_negative",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "file_name",
            "version",
            name="uq_bid_documents_file_name_version",
        ),
    )
    op.create_index(
        "ix_bid_documents_file_name_hash",
        TABLE_NAME,
        ["file_name", "file_hash"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_bid_documents_file_name_hash", table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
