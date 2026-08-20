from __future__ import annotations

import importlib


MIGRATION_MODULE = "migrations.versions.20260820_20_simplify_category_boundaries"


def _capture_operations(monkeypatch):
    """记录边界收敛迁移的 DDL 和数据同步顺序。"""
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, object]] = []
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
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
        "add_column",
        lambda table_name, column: operations.append(
            ("add_column", (table_name, column))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "alter_column",
        lambda table_name, column_name, **kwargs: operations.append(
            ("alter_column", (table_name, column_name, kwargs))
        ),
    )
    return migration, operations


def test_upgrade_drops_obsolete_fields_and_upserts_all_document_boundaries(
    monkeypatch,
) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.upgrade()

    assert migration.down_revision == "20260820_19"
    assert migration.DROPPED_COLUMNS == ("key_difference", "shared_features")
    assert len(migration.DOCUMENT_BOUNDARIES) == 9
    assert "心电采集终端" in migration.REQUIRED_CATEGORY_NAMES
    assert "心电数据服务与运营平台" in migration.REQUIRED_CATEGORY_NAMES
    assert operations[0] == ("execute", migration.PRECONDITION_SQL)
    assert operations[1:3] == [
        ("drop_column", (migration.BOUNDARY_TABLE_NAME, "key_difference")),
        ("drop_column", (migration.BOUNDARY_TABLE_NAME, "shared_features")),
    ]
    assert operations[-1] == ("execute", migration.UPSERT_BOUNDARIES_SQL)
    assert "ON CONFLICT (category_a_id, category_b_id) DO UPDATE" in (
        migration.UPSERT_BOUNDARIES_SQL
    )


def test_downgrade_restores_known_historical_values_without_fabrication(
    monkeypatch,
) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.downgrade()

    assert operations[0][0] == "execute"
    assert operations[0][1] == migration.DOWNGRADE_PRECONDITION_SQL
    assert [payload[1].name for name, payload in operations if name == "add_column"] == [
        "key_difference",
        "shared_features",
    ]
    assert ("execute", migration.RESTORE_LEGACY_BOUNDARIES_SQL) in operations
    assert any(
        name == "alter_column"
        and payload[1] == "key_difference"
        and payload[2]["nullable"] is False
        for name, payload in operations
    )
