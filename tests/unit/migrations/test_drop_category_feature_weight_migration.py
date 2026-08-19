from __future__ import annotations

import importlib


MIGRATION_MODULE = "migrations.versions.20260819_15_drop_category_feature_weight"


def _capture_operations(monkeypatch):
    """记录迁移的结构操作，验证不可恢复字段的升级与降级契约。"""
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, object]] = []
    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table_name, **_: operations.append(
            ("drop_constraint", f"{table_name}.{name}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_column",
        lambda table_name, column_name: operations.append(
            ("drop_column", f"{table_name}.{column_name}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "add_column",
        lambda table_name, column: operations.append(
            ("add_column", (table_name, column))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table_name, condition: operations.append(
            ("create_constraint", (name, table_name, condition))
        ),
    )
    return migration, operations


def test_upgrade_drops_weight_constraint_before_column(monkeypatch) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.upgrade()

    assert migration.down_revision == "20260819_14"
    assert operations == [
        (
            "drop_constraint",
            f"{migration.FEATURE_TABLE_NAME}."
            f"{migration.SEMANTIC_WEIGHT_CONSTRAINT_NAME}",
        ),
        (
            "drop_column",
            f"{migration.FEATURE_TABLE_NAME}.{migration.WEIGHT_COLUMN_NAME}",
        ),
    ]


def test_downgrade_restores_nullable_weight_schema_without_historical_values(
    monkeypatch,
) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.downgrade()

    operation, payload = operations[0]
    assert operation == "add_column"
    table_name, column = payload
    assert table_name == migration.FEATURE_TABLE_NAME
    assert column.name == migration.WEIGHT_COLUMN_NAME
    assert column.nullable is True
    assert column.type.precision == migration.WEIGHT_PRECISION
    assert column.type.scale == migration.WEIGHT_SCALE
    assert operations[1] == (
        "create_constraint",
        (
            migration.SEMANTIC_WEIGHT_CONSTRAINT_NAME,
            migration.FEATURE_TABLE_NAME,
            migration.SEMANTIC_WEIGHT_CHECK_SQL,
        ),
    )
