from __future__ import annotations

import importlib


MIGRATION_MODULE = "migrations.versions.20260820_22_create_bid_documents"


def test_bid_document_migration_creates_nullable_classified_metadata(
    monkeypatch,
) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    tables: dict[str, set[str]] = {}
    columns: dict[str, dict[str, object]] = {}
    constraints: list[str] = []
    indexes: list[str] = []

    def create_table(name, *items, **_kwargs):
        tables[name] = {
            item.name for item in items if getattr(item, "name", None) is not None
        }
        columns[name] = {
            item.name: item
            for item in items
            if item.__class__.__name__ == "Column"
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

    migration.upgrade()

    assert migration.down_revision == "20260820_21"
    assert {
        "id",
        "file_name",
        "file_format",
        "file_hash",
        "version",
        "upload_date",
        "page_count",
        "object_key",
        "document_type",
    }.issubset(tables["bid_documents"])
    file_format_column = columns["bid_documents"]["file_format"]
    assert file_format_column.nullable is False
    assert file_format_column.type.length == migration.DOCUMENT_FORMAT_MAX_LENGTH
    assert "file_format IN ('PDF', 'DOCX')" in constraints
    assert any(
        "document_type IS NULL" in value
        and "TENDER_DOCUMENT" in value
        and "DEVICE_PARAMETER_DOCUMENT" in value
        for value in constraints
    )
    assert indexes == ["ix_bid_documents_file_name_hash"]


def test_bid_document_migration_downgrade_drops_only_the_new_table(
    monkeypatch,
) -> None:
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, str]] = []
    monkeypatch.setattr(
        migration.op,
        "drop_index",
        lambda name, **_kwargs: operations.append(("index", name)),
    )
    monkeypatch.setattr(
        migration.op,
        "drop_table",
        lambda name: operations.append(("table", name)),
    )

    migration.downgrade()

    assert operations == [
        ("index", "ix_bid_documents_file_name_hash"),
        ("table", "bid_documents"),
    ]
