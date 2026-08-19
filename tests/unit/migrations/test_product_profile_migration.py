from __future__ import annotations

import importlib


def test_product_profile_migration_creates_three_tables_and_backfills_queue(
    monkeypatch,
) -> None:
    migration = importlib.import_module(
        "migrations.versions.20260811_13_create_product_profiles"
    )
    tables: dict[str, set[str]] = {}
    indexes: list[str] = []
    statements: list[str] = []

    def create_table(name, *items, **_):
        tables[name] = {
            item.name for item in items if getattr(item, "name", None) is not None
        }

    monkeypatch.setattr(migration.op, "create_table", create_table)
    monkeypatch.setattr(
        migration.op,
        "create_index",
        lambda name, *_args, **_kwargs: indexes.append(name),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: statements.append(str(statement)),
    )

    migration.upgrade()

    assert set(tables) == {
        "product_profiles",
        "product_profile_features",
        "product_profile_embeddings",
    }
    assert {"status", "generation", "lease_owner", "lease_until"}.issubset(
        tables["product_profiles"]
    )
    assert any("profile_claim" in name for name in indexes)
    assert any(
        "INSERT INTO product_profiles" in statement and "FROM products" in statement
        for statement in statements
    )
