from __future__ import annotations

import importlib


MIGRATION_MODULE = "migrations.versions.20260819_17_collapse_category_semantics"


def _capture_operations(monkeypatch):
    """记录迁移操作，验证收敛前校验、结构变更和向量失效顺序。"""
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, object]] = []
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )
    monkeypatch.setattr(
        migration.op,
        "alter_column",
        lambda table_name, column_name, **kwargs: operations.append(
            ("alter_column", (table_name, column_name, kwargs))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "add_column",
        lambda table_name, column: operations.append(("add_column", (table_name, column))),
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
        "drop_column",
        lambda table_name, column_name: operations.append(
            ("drop_column", (table_name, column_name))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table_name, condition: operations.append(
            ("create_check_constraint", (table_name, name, condition))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_unique_constraint",
        lambda name, table_name, columns: operations.append(
            ("create_unique_constraint", (table_name, name, tuple(columns)))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_index",
        lambda name, **_: operations.append(("drop_index", name)),
    )
    monkeypatch.setattr(
        migration.op,
        "create_index",
        lambda name, table_name, columns: operations.append(
            ("create_index", (table_name, name, tuple(columns)))
        ),
    )
    return migration, operations


def test_upgrade_collapses_each_category_aspect_and_invalidates_vectors(monkeypatch) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.upgrade()

    assert migration.down_revision == "20260819_16"
    assert migration.CONTENT_COLUMN_NAME == "content"
    assert migration.ASPECT_COLUMN_NAME == "aspect"
    assert "COUNT(DISTINCT feature_type) <> 5" in migration.PRECONDITION_SQL
    assert "row_number() OVER" in migration.COLLAPSE_CONTENT_SQL
    assert "row_number || '.'" in migration.COLLAPSE_CONTENT_SQL
    assert "product_category_embeddings" in migration.INVALIDATE_VECTORS_SQL
    assert operations[0][0] == "execute"
    assert (
        "alter_column",
        (
            migration.FEATURE_TABLE_NAME,
            "feature_type",
            {"new_column_name": "aspect"},
        ),
    ) in operations
    assert (
        "create_unique_constraint",
        (
            migration.FEATURE_TABLE_NAME,
            migration.FEATURE_UNIQUE_CONSTRAINT_NAME,
            ("category_id", "aspect"),
        ),
    ) in operations


def test_downgrade_preserves_merged_content_without_fabricating_descriptions(monkeypatch) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.downgrade()

    assert "description = NULL" in migration.DOWNGRADE_DATA_SQL
    assert (
        "alter_column",
        (
            migration.FEATURE_TABLE_NAME,
            "aspect",
            {"new_column_name": "feature_type"},
        ),
    ) in operations
