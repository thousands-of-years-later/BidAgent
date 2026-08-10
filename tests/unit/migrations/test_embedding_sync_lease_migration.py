from __future__ import annotations

import importlib


def test_embedding_sync_migration_adds_generation_leases_and_claim_indexes(
    monkeypatch,
) -> None:
    migration = importlib.import_module(
        "migrations.versions.20260810_09_add_embedding_sync_leases"
    )
    operations: list[tuple[str, str]] = []

    monkeypatch.setattr(
        migration.op,
        "add_column",
        lambda table, column: operations.append(
            ("add_column", f"{table}.{column.name}")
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
        "create_index",
        lambda name, table, columns, **_: operations.append(
            ("index", f"{table}.{name}:{','.join(columns)}")
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table, **_: operations.append(("drop", f"{table}.{name}")),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )

    migration.upgrade()

    added = {value for operation, value in operations if operation == "add_column"}
    assert {
        "product_categories.embedding_generation",
        "product_categories.embedding_lease_owner",
        "product_categories.embedding_lease_until",
        "product_semantic_texts.embedding_generation",
        "product_semantic_texts.embedding_lease_owner",
        "product_semantic_texts.embedding_lease_until",
    } <= added
    assert any("generation_positive" in value for operation, value in operations if operation == "check")
    assert any("embedding_claim" in value for operation, value in operations if operation == "index")
    assert any("NOT_APPLICABLE" in value for operation, value in operations if operation == "check")
