from __future__ import annotations

import importlib


MIGRATION_MODULE = (
    "migrations.versions.20260820_18_add_category_composite_profile"
)


def _capture_operations(monkeypatch):
    """记录迁移操作，验证约束、回填和向量失效的事务内顺序。"""
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, object]] = []
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table_name, **_: operations.append(
            ("drop_constraint", (table_name, name))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table_name, condition: operations.append(
            ("create_check_constraint", (table_name, name, condition))
        ),
    )
    return migration, operations


def test_upgrade_backfills_composite_profiles_and_invalidates_old_vectors(
    monkeypatch,
) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.upgrade()

    assert migration.down_revision == "20260819_17"
    assert "综合画像" in migration.FEATURE_ASPECT_CHECK_SQL
    assert "INSERT INTO product_category_features" in migration.BACKFILL_COMPOSITES_SQL
    assert "类名：" in migration.BACKFILL_COMPOSITES_SQL
    assert "概述：" in migration.BACKFILL_COMPOSITES_SQL
    assert "5类语义画像：" in migration.BACKFILL_COMPOSITES_SQL
    assert "COUNT(DISTINCT features.aspect) = 5" in migration.BACKFILL_COMPOSITES_SQL
    assert "DELETE FROM product_category_embeddings" in migration.INVALIDATE_VECTORS_SQL
    assert operations[0] == (
        "drop_constraint",
        (
            migration.FEATURE_TABLE_NAME,
            migration.FEATURE_TYPE_CONSTRAINT_NAME,
        ),
    )
    assert operations[1][0] == "create_check_constraint"
    assert operations[2] == ("execute", migration.BACKFILL_COMPOSITES_SQL)


def test_downgrade_removes_composites_before_restoring_five_aspect_constraint(
    monkeypatch,
) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.downgrade()

    assert "aspect = '综合画像'" in migration.DELETE_COMPOSITES_SQL
    assert "综合画像" not in migration.BASE_FEATURE_ASPECT_CHECK_SQL
    assert operations[0] == ("execute", migration.DELETE_COMPOSITES_SQL)
    assert operations[1] == (
        "drop_constraint",
        (
            migration.FEATURE_TABLE_NAME,
            migration.FEATURE_TYPE_CONSTRAINT_NAME,
        ),
    )
    assert operations[2][0] == "create_check_constraint"
