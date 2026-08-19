from __future__ import annotations

import importlib


def test_status_collapse_migration_maps_legacy_values_before_tightening_checks(
    monkeypatch,
) -> None:
    """升级必须先完成有损映射，才能将数据库约束收紧为两种状态。"""
    migration = importlib.import_module(
        "migrations.versions.20260819_16_collapse_selected_status_enums"
    )
    executed_sql: list[str] = []
    dropped_constraints: list[tuple[str, str]] = []
    created_constraints: list[tuple[str, str, str]] = []
    added_columns: list[tuple[str, str]] = []

    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: executed_sql.append(str(statement)),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table_name, **_kwargs: dropped_constraints.append(
            (name, table_name)
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table_name, condition: created_constraints.append(
            (name, table_name, condition)
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "add_column",
        lambda table_name, column: added_columns.append((table_name, column.name)),
    )

    migration.upgrade()

    migration_sql = "\n".join(executed_sql)
    assert "'ACTIVE' THEN 'DONE'" in migration_sql
    assert "ELSE 'NOT_DONE' END" in migration_sql
    assert "'READY' THEN 'DONE'" in migration_sql
    assert "'READY', 'NOT_APPLICABLE'" in migration_sql
    assert "embedding_status = 'FAILED'" in migration_sql
    assert ("product_categories", "embedding_error_code") in added_columns
    assert ("ck_product_categories_status", "product_categories") in dropped_constraints
    assert (
        "ck_product_categories_embedding_status",
        "product_categories",
        "embedding_status IN ('DONE', 'NOT_DONE')",
    ) in created_constraints
