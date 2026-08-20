from __future__ import annotations

import importlib


MIGRATION_MODULE = (
    "migrations.versions.20260820_21_create_product_category_classifications"
)


def test_classification_migration_creates_audited_queue_and_backfills_products(
    monkeypatch,
) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    tables: dict[str, set[str]] = {}
    indexes: list[str] = []
    statements: list[str] = []

    def create_table(name, *items, **_kwargs):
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

    assert migration.down_revision == "20260820_20"
    assert set(tables) == {
        "product_category_classification_analyses",
        "product_category_classification_runs",
        "product_category_human_reviews",
    }
    assert {
        "product_id",
        "status",
        "machine_decision",
        "final_decision",
        "version",
        "lease_owner",
        "lease_until",
        "projection_status",
    }.issubset(tables["product_category_classification_analyses"])
    assert {
        "scores",
        "weights",
        "top1_category_id",
        "top2_category_id",
        "boundary_snapshot",
        "rag_evidence",
    }.issubset(tables["product_category_classification_runs"])
    assert any("classification_claim" in name for name in indexes)
    assert any(
        "INSERT INTO product_category_classification_analyses" in statement
        and "FROM products" in statement
        for statement in statements
    )


def test_classification_migration_downgrade_drops_children_before_parent(
    monkeypatch,
) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    dropped: list[str] = []
    monkeypatch.setattr(migration.op, "drop_index", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(migration.op, "drop_table", lambda name: dropped.append(name))

    migration.downgrade()

    assert dropped == [
        "product_category_human_reviews",
        "product_category_classification_runs",
        "product_category_classification_analyses",
    ]
