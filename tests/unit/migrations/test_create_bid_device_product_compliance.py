from __future__ import annotations

import importlib


MIGRATION_MODULE = (
    "migrations.versions.20260903_28_create_bid_device_product_compliance"
)


def test_migration_creates_six_current_and_audit_tables(monkeypatch) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    tables: dict[str, set[str]] = {}
    indexes: list[str] = []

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

    migration.upgrade()

    assert migration.down_revision == "20260903_27"
    assert set(tables) == {
        "bid_device_product_compliance_analyses",
        "bid_device_product_tasks",
        "bid_device_product_compliance_runs",
        "bid_device_product_requirement_results",
        "bid_device_product_compliance_steps",
        "bid_device_product_compliance_reviews",
    }
    assert {"device_input_fingerprint", "product_scope_fingerprint"}.issubset(
        tables["bid_device_product_compliance_analyses"]
    )
    assert {"lease_owner", "lease_until", "generation"}.issubset(
        tables["bid_device_product_tasks"]
    )
    assert {"machine_decision", "final_decision", "evidence"}.issubset(
        tables["bid_device_product_requirement_results"]
    )
    assert "ix_bid_device_product_tasks_claim" in indexes


def test_migration_downgrade_drops_dependencies_before_analysis(monkeypatch) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    dropped: list[str] = []
    monkeypatch.setattr(migration.op, "drop_index", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(migration.op, "drop_table", lambda name: dropped.append(name))

    migration.downgrade()

    assert dropped == [
        "bid_device_product_compliance_reviews",
        "bid_device_product_compliance_steps",
        "bid_device_product_requirement_results",
        "bid_device_product_compliance_runs",
        "bid_device_product_tasks",
        "bid_device_product_compliance_analyses",
    ]
