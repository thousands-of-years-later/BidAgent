"""将向量模型契约迁移为阿里云 text-embedding-v4。

修订版本：20260810_08
基于版本：20260808_07
创建时间：2026-08-10
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260810_08"
down_revision: str | Sequence[str] | None = "20260808_07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_EMBEDDING_MODEL = "qwen3.7-text-embedding"
NEW_EMBEDDING_MODEL = "text-embedding-v4"


def upgrade() -> None:
    """切换模型契约，并使所有旧模型生成结果失效以等待安全重建。"""
    # 类别元数据无法证明 Elasticsearch 旧向量由新模型生成，必须直接失效。
    op.execute(sa.text("DELETE FROM product_category_embeddings"))
    op.execute(
        sa.text(
            "UPDATE product_categories "
            "SET embedding_status = 'DIRTY', updated_at = CURRENT_TIMESTAMP"
        )
    )
    op.drop_constraint(
        "ck_product_category_embeddings_model",
        "product_category_embeddings",
        type_="check",
    )
    op.create_check_constraint(
        "ck_product_category_embeddings_model",
        "product_category_embeddings",
        f"model_name = '{NEW_EMBEDDING_MODEL}'",
    )

    # 产品语义文本保留确定性源文本和哈希，只替换模型并清空旧写回状态。
    op.drop_constraint(
        "ck_product_semantic_texts_embedding_model",
        "product_semantic_texts",
        type_="check",
    )
    op.execute(
        sa.text(
            "UPDATE product_semantic_texts "
            f"SET embedding_model = '{NEW_EMBEDDING_MODEL}', "
            "embedding_status = 'DIRTY', error_code = NULL, embedded_at = NULL, "
            "updated_at = CURRENT_TIMESTAMP"
        )
    )
    op.create_check_constraint(
        "ck_product_semantic_texts_embedding_model",
        "product_semantic_texts",
        f"embedding_model = '{NEW_EMBEDDING_MODEL}'",
    )
    op.execute(
        sa.text(
            "UPDATE products "
            "SET embedding_status = 'DIRTY', updated_at = CURRENT_TIMESTAMP"
        )
    )


def downgrade() -> None:
    """恢复旧模型约束；向量仍保持失效状态，不能伪造已恢复的数据。"""
    op.execute(sa.text("DELETE FROM product_category_embeddings"))
    op.execute(
        sa.text(
            "UPDATE product_categories "
            "SET embedding_status = 'DIRTY', updated_at = CURRENT_TIMESTAMP"
        )
    )
    op.drop_constraint(
        "ck_product_category_embeddings_model",
        "product_category_embeddings",
        type_="check",
    )
    op.create_check_constraint(
        "ck_product_category_embeddings_model",
        "product_category_embeddings",
        f"model_name = '{OLD_EMBEDDING_MODEL}'",
    )

    op.drop_constraint(
        "ck_product_semantic_texts_embedding_model",
        "product_semantic_texts",
        type_="check",
    )
    op.execute(
        sa.text(
            "UPDATE product_semantic_texts "
            f"SET embedding_model = '{OLD_EMBEDDING_MODEL}', "
            "embedding_status = 'DIRTY', error_code = NULL, embedded_at = NULL, "
            "updated_at = CURRENT_TIMESTAMP"
        )
    )
    op.create_check_constraint(
        "ck_product_semantic_texts_embedding_model",
        "product_semantic_texts",
        f"embedding_model = '{OLD_EMBEDDING_MODEL}'",
    )
    op.execute(
        sa.text(
            "UPDATE products "
            "SET embedding_status = 'DIRTY', updated_at = CURRENT_TIMESTAMP"
        )
    )
