from __future__ import annotations

import importlib


MIGRATION_MODULE = "migrations.versions.20260819_14_drop_product_category_examples"


def _capture_operations(monkeypatch):
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, str]] = []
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
            ("add_column", f"{table_name}.{column.name}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "alter_column",
        lambda table_name, column_name, **kwargs: operations.append(
            ("alter_column", f"{table_name}.{column_name}:{kwargs}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table_name, condition: operations.append(
            ("create_constraint", f"{table_name}.{name}:{condition}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )
    return migration, operations


def test_upgrade_drops_examples_constraint_before_column(monkeypatch) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.upgrade()

    assert migration.down_revision == "20260811_13"
    assert operations == [
        (
            "drop_constraint",
            "product_categories.ck_product_categories_examples_object",
        ),
        ("drop_column", "product_categories.examples"),
    ]


def test_downgrade_restores_empty_examples_without_claiming_data_recovery(monkeypatch) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.downgrade()

    assert operations[0] == ("add_column", "product_categories.examples")
    assert any(
        operation == "execute" and "SET examples = '{}'::jsonb" in value
        for operation, value in operations
    )
    assert any(
        operation == "create_constraint"
        and "ck_product_categories_examples_object" in value
        and "jsonb_typeof(examples) = 'object'" in value
        for operation, value in operations
    )
