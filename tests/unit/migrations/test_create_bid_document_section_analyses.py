from __future__ import annotations

import importlib


MIGRATION_MODULE = (
    "migrations.versions.20260821_23_create_bid_document_section_analyses"
)


def test_migration_creates_task_table_without_historical_backfill(monkeypatch) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    tables: dict[str, set[str]] = {}
    constraints: list[str] = []
    indexes: list[str] = []
    executed_sql: list[object] = []

    def create_table(name, *items, **_kwargs):
        tables[name] = {
            item.name for item in items if getattr(item, "name", None) is not None
        }
        constraints.extend(
            str(item.sqltext) for item in items if hasattr(item, "sqltext")
        )

    monkeypatch.setattr(migration.op, "create_table", create_table)
    monkeypatch.setattr(
        migration.op,
        "create_index",
        lambda name, *_args, **_kwargs: indexes.append(name),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: executed_sql.append(statement),
    )

    migration.upgrade()

    assert migration.down_revision == "20260820_22"
    assert {
        "id",
        "document_id",
        "status",
        "selected_section_identifier",
        "candidates",
        "page_count",
        "document_ir_object_key",
        "failure_stage",
        "error_code",
        "version",
        "attempt_count",
        "lease_owner",
        "lease_until",
        "created_at",
        "updated_at",
    }.issubset(tables["bid_document_section_analyses"])
    assert any("COMPLETED" in value and "FAILED" in value for value in constraints)
    assert indexes == ["ix_bid_document_section_analysis_claim"]
    assert executed_sql == []

