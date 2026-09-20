from __future__ import annotations

import importlib


MIGRATION_MODULE = (
    "migrations.versions.20260903_27_create_bid_device_category_classifications"
)


def test_migration_creates_device_classification_audit_tables_and_backfill(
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

    assert migration.down_revision == "20260824_26"
    assert set(tables) == {
        "bid_device_category_classification_analyses",
        "bid_device_category_classification_runs",
        "bid_device_category_human_reviews",
    }
    assert {
        "device_id",
        "status",
        "machine_decision",
        "final_decision",
        "generation",
        "lease_owner",
        "lease_until",
    }.issubset(tables["bid_device_category_classification_analyses"])
    assert {
        "device_input_fingerprint",
        "taxonomy_fingerprint",
        "run_data",
    }.issubset(tables["bid_device_category_classification_runs"])
    assert any("device_category_claim" in name for name in indexes)
    assert any(
        "INSERT INTO bid_device_category_classification_analyses" in statement
        and "FROM bid_tender_devices" in statement
        for statement in statements
    )


def test_migration_downgrade_drops_children_before_parent(monkeypatch) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    dropped: list[str] = []
    monkeypatch.setattr(migration.op, "drop_index", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(migration.op, "drop_table", lambda name: dropped.append(name))

    migration.downgrade()

    assert dropped == [
        "bid_device_category_human_reviews",
        "bid_device_category_classification_runs",
        "bid_device_category_classification_analyses",
    ]

