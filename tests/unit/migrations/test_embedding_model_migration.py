from __future__ import annotations

import importlib


def test_embedding_model_migration_replaces_contract_and_invalidates_old_vectors(
    monkeypatch,
) -> None:
    migration = importlib.import_module(
        "migrations.versions.20260810_08_migrate_embedding_model_to_text_embedding_v4"
    )
    operations: list[tuple[str, str]] = []

    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table, **_: operations.append(("drop", f"{table}.{name}")),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table, condition: operations.append(
            ("create", f"{table}.{name}:{condition}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )

    migration.upgrade()

    executed_sql = "\n".join(value for operation, value in operations if operation == "execute")
    assert "DELETE FROM product_category_embeddings" in executed_sql
    assert "embedding_status = 'DIRTY'" in executed_sql
    assert "embedding_model = 'text-embedding-v4'" in executed_sql
    assert any(
        operation == "create" and "model_name = 'text-embedding-v4'" in value
        for operation, value in operations
    )
