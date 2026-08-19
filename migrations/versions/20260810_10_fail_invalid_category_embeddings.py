"""隔离无法向量化的不完整 ACTIVE 历史类别。

修订版本：20260810_10
基于版本：20260810_09
创建时间：2026-08-10
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260810_10"
down_revision: str | Sequence[str] | None = "20260810_09"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """将缺少任一必需语义特征的 ACTIVE 待处理类别确定性标记为 FAILED。"""
    op.execute(
        sa.text(
            """
            UPDATE product_categories AS c
            SET embedding_status = 'FAILED',
                embedding_lease_owner = NULL,
                embedding_lease_until = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE c.status = 'ACTIVE'
              AND c.embedding_status = 'DIRTY'
              AND EXISTS (
                  SELECT 1
                  FROM (
                      VALUES
                          ('用途'),
                          ('适用场景'),
                          ('适用对象'),
                          ('功能'),
                          ('核心技术')
                  ) AS required_features(feature_type)
                  WHERE NOT EXISTS (
                      SELECT 1
                      FROM product_category_features AS f
                      WHERE f.category_id = c.id
                        AND f.feature_type = required_features.feature_type
                  )
              )
            """
        )
    )


def downgrade() -> None:
    """数据隔离不可逆；无法区分迁移前失败与本迁移识别的失败记录。"""
    # 保持 FAILED 是安全降级：补齐特征后，正式 update 流程仍会重新置为 DIRTY。
