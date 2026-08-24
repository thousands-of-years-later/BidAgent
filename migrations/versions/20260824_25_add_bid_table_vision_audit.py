"""增加招标表格视觉模型审计字段和失败阶段。"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260824_25"
down_revision: str | Sequence[str] | None = "20260822_24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "bid_device_library_extractions",
        sa.Column("vision_model_name", sa.String(length=128), nullable=True),
    )
    op.drop_constraint(
        "ck_bid_device_library_failure_stage",
        "bid_device_library_extractions",
        type_="check",
    )
    op.create_check_constraint(
        "ck_bid_device_library_failure_stage",
        "bid_device_library_extractions",
        "failure_stage IS NULL OR failure_stage IN "
        "('ARTIFACT','TYPOGRAPHY','LLM','VISION','PERSISTENCE')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_bid_device_library_failure_stage",
        "bid_device_library_extractions",
        type_="check",
    )
    # 旧版本没有 VISION 枚举。降级前把既有视觉技术失败映射到旧版最接近的
    # LLM 阶段，否则重建旧约束时会因历史 VISION 行而中断整个迁移事务。
    op.execute(
        "UPDATE bid_device_library_extractions "
        "SET failure_stage = 'LLM' WHERE failure_stage = 'VISION'"
    )
    op.create_check_constraint(
        "ck_bid_device_library_failure_stage",
        "bid_device_library_extractions",
        "failure_stage IS NULL OR failure_stage IN "
        "('ARTIFACT','TYPOGRAPHY','LLM','PERSISTENCE')",
    )
    op.drop_column("bid_device_library_extractions", "vision_model_name")
