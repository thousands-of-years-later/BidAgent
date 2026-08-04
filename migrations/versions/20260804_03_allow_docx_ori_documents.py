"""允许原始产品文档使用 DOCX 格式。

修订版本：20260804_03
基于版本：20260804_02
创建时间：2026-08-04
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260804_03"
down_revision: str | Sequence[str] | None = "20260804_02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


ORI_DOCUMENTS_TABLE_NAME = "ori_documents"
PDF_FORMAT_VALUE = "PDF"
DOCX_FORMAT_VALUE = "DOCX"
OLD_FILE_FORMAT_CONSTRAINT_NAME = "ck_ori_documents_file_format_pdf"
SUPPORTED_FILE_FORMAT_CONSTRAINT_NAME = "ck_ori_documents_file_format_supported"
SUPPORTED_FILE_FORMAT_CONSTRAINT_SQL = (
    f"file_format IN ('{PDF_FORMAT_VALUE}', '{DOCX_FORMAT_VALUE}')"
)
PDF_ONLY_FILE_FORMAT_CONSTRAINT_SQL = f"file_format = '{PDF_FORMAT_VALUE}'"
DOCX_DOCUMENT_COUNT_SQL = sa.text(
    f"SELECT count(*) FROM {ORI_DOCUMENTS_TABLE_NAME} "
    f"WHERE file_format = '{DOCX_FORMAT_VALUE}'"
)


def upgrade() -> None:
    """将格式约束从仅 PDF 扩展到 PDF 与 DOCX。"""
    op.drop_constraint(
        OLD_FILE_FORMAT_CONSTRAINT_NAME,
        ORI_DOCUMENTS_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        SUPPORTED_FILE_FORMAT_CONSTRAINT_NAME,
        ORI_DOCUMENTS_TABLE_NAME,
        SUPPORTED_FILE_FORMAT_CONSTRAINT_SQL,
    )


def downgrade() -> None:
    """仅在没有 DOCX 数据时恢复旧约束，避免删除历史文档。"""
    connection = op.get_bind()
    docx_document_count = connection.execute(DOCX_DOCUMENT_COUNT_SQL).scalar_one()
    if docx_document_count:
        raise RuntimeError(
            "Cannot downgrade while ori_documents contains DOCX records"
        )

    op.drop_constraint(
        SUPPORTED_FILE_FORMAT_CONSTRAINT_NAME,
        ORI_DOCUMENTS_TABLE_NAME,
        type_="check",
    )
    op.create_check_constraint(
        OLD_FILE_FORMAT_CONSTRAINT_NAME,
        ORI_DOCUMENTS_TABLE_NAME,
        PDF_ONLY_FILE_FORMAT_CONSTRAINT_SQL,
    )
