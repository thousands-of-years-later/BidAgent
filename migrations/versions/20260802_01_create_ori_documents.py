"""创建原始产品文档元数据。

修订版本：20260802_01
基于版本：
创建时间：2026-08-02 13:30:00

"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260802_01"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ori_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("file_format", sa.String(length=8), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("upload_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.CheckConstraint("file_format = 'PDF'", name="ck_ori_documents_file_format_pdf"),
        sa.CheckConstraint("version >= 1", name="ck_ori_documents_version_positive"),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count >= 0",
            name="ck_ori_documents_page_count_non_negative",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("file_name", "version", name="uq_ori_documents_file_name_version"),
    )
    op.create_index(
        "ix_ori_documents_file_name_hash",
        "ori_documents",
        ["file_name", "file_hash"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_ori_documents_file_name_hash", table_name="ori_documents")
    op.drop_table("ori_documents")
