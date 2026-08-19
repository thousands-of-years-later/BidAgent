from __future__ import annotations

import importlib


def test_reset_product_data_migration_deletes_all_document_data_before_relaxing_category(
    monkeypatch,
) -> None:
    migration = importlib.import_module(
        "migrations.versions.20260811_11_reset_product_data"
    )
    operations: list[tuple[str, str]] = []

    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table, **_: operations.append(("drop", f"{table}.{name}")),
    )
    monkeypatch.setattr(
        migration.op,
        "alter_column",
        lambda table, column, **kwargs: operations.append(
            ("alter", f"{table}.{column}:{kwargs.get('nullable')}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table, condition: operations.append(
            ("check", f"{table}.{name}:{condition}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_foreign_key",
        lambda name, source, target, local, remote, **_: operations.append(
            (
                "foreign_key",
                f"{source}.{name}:{','.join(local)}->{target}.{','.join(remote)}",
            )
        ),
    )

    migration.upgrade()

    executed_sql = [value for operation, value in operations if operation == "execute"]
    expected_tables = (
        "product_document_model_scope_analyses",
        "product_document_human_reviews",
        "product_document_analysis_steps",
        "product_semantic_texts",
        "product_specifications",
        "products",
        "product_document_scope_analyses",
        "ori_documents",
    )
    positions = [
        next(index for index, statement in enumerate(executed_sql) if table in statement)
        for table in expected_tables
    ]
    assert positions == sorted(positions)
    assert ("alter", "products.category_id:True") in operations
    assert ("alter", "products.category_level:True") in operations
    assert any(
        operation == "check"
        and "category_id IS NULL AND category_level IS NULL" in value
        and "category_id IS NOT NULL AND category_level IS NOT NULL" in value
        for operation, value in operations
    )
    assert any(
        operation == "foreign_key"
        and "category_id,category_level" in value
        and "product_categories.id,category_level" in value
        for operation, value in operations
    )
