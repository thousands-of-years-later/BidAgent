"""为设备参数文件增加独立排队状态与解析产物审计字段。"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260824_26"
down_revision: str | Sequence[str] | None = "20260824_25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


EXTRACTION_TABLE = "bid_device_library_extractions"
OBJECT_KEY_MAX_LENGTH = 512


def upgrade() -> None:
    op.add_column(
        EXTRACTION_TABLE,
        sa.Column(
            "middle_json_object_key",
            sa.String(length=OBJECT_KEY_MAX_LENGTH),
            nullable=True,
        ),
    )
    op.add_column(
        EXTRACTION_TABLE,
        sa.Column(
            "content_list_object_key",
            sa.String(length=OBJECT_KEY_MAX_LENGTH),
            nullable=True,
        ),
    )
    op.add_column(
        EXTRACTION_TABLE,
        sa.Column(
            "document_ir_object_key",
            sa.String(length=OBJECT_KEY_MAX_LENGTH),
            nullable=True,
        ),
    )
    op.drop_constraint(
        "ck_bid_device_library_status",
        EXTRACTION_TABLE,
        type_="check",
    )
    op.create_check_constraint(
        "ck_bid_device_library_status",
        EXTRACTION_TABLE,
        "status IN ('QUEUED','WAITING_FOR_SECTION','EXTRACTING','COMPLETED',"
        "'NEEDS_HUMAN_REVIEW','FAILED')",
    )
    op.drop_constraint(
        "ck_bid_device_library_failure_stage",
        EXTRACTION_TABLE,
        type_="check",
    )
    op.create_check_constraint(
        "ck_bid_device_library_failure_stage",
        EXTRACTION_TABLE,
        "failure_stage IS NULL OR failure_stage IN "
        "('PARSER','ARTIFACT','TYPOGRAPHY','LLM','VISION','PERSISTENCE')",
    )
    # 为历史已上传的设备参数文件补建任务，不影响已有招标任务。
    op.execute(
        """
        INSERT INTO bid_device_library_extractions (
            id, document_id, status, prompt_versions,
            review_issues, version, generation, attempt_count, created_at, updated_at
        )
        SELECT gen_random_uuid(), d.id, 'QUEUED', '{}'::jsonb, '[]'::jsonb,
               1, 1, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        FROM bid_documents AS d
        WHERE d.document_type = 'DEVICE_PARAMETER_DOCUMENT'
        ON CONFLICT (document_id) DO NOTHING
        """
    )


def downgrade() -> None:
    # 旧版本不能表示设备参数任务，先删除这些任务及其级联设备事实。
    op.execute(
        "DELETE FROM bid_device_library_extractions AS e "
        "USING bid_documents AS d "
        "WHERE e.document_id = d.id "
        "AND d.document_type = 'DEVICE_PARAMETER_DOCUMENT'"
    )
    op.drop_constraint(
        "ck_bid_device_library_failure_stage",
        EXTRACTION_TABLE,
        type_="check",
    )
    op.execute(
        "UPDATE bid_device_library_extractions "
        "SET failure_stage = 'ARTIFACT' WHERE failure_stage = 'PARSER'"
    )
    op.create_check_constraint(
        "ck_bid_device_library_failure_stage",
        EXTRACTION_TABLE,
        "failure_stage IS NULL OR failure_stage IN "
        "('ARTIFACT','TYPOGRAPHY','LLM','VISION','PERSISTENCE')",
    )
    op.drop_constraint(
        "ck_bid_device_library_status",
        EXTRACTION_TABLE,
        type_="check",
    )
    op.create_check_constraint(
        "ck_bid_device_library_status",
        EXTRACTION_TABLE,
        "status IN ('WAITING_FOR_SECTION','EXTRACTING','COMPLETED',"
        "'NEEDS_HUMAN_REVIEW','FAILED')",
    )
    op.drop_column(EXTRACTION_TABLE, "document_ir_object_key")
    op.drop_column(EXTRACTION_TABLE, "content_list_object_key")
    op.drop_column(EXTRACTION_TABLE, "middle_json_object_key")
