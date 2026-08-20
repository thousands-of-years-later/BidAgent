from __future__ import annotations

import importlib

from app.domain.category_profile import CATEGORY_EMBEDDING_MODEL


MIGRATION_MODULE = (
    "migrations.versions.20260820_19_merge_category_embeddings_into_features"
)


def _capture_operations(monkeypatch):
    """记录迁移 DDL，验证新列、约束、旧表删除和同步代次失效顺序。"""
    migration = importlib.import_module(MIGRATION_MODULE)
    operations: list[tuple[str, object]] = []
    for operation_name in (
        "add_column",
        "create_check_constraint",
        "drop_constraint",
        "drop_table",
        "create_table",
        "create_index",
        "drop_index",
        "drop_column",
    ):
        monkeypatch.setattr(
            migration.op,
            operation_name,
            lambda *args, _name=operation_name, **kwargs: operations.append(
                (_name, (args, kwargs))
            ),
        )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: operations.append(("execute", str(statement))),
    )
    return migration, operations


def test_upgrade_moves_vector_metadata_to_features_and_invalidates_es(monkeypatch) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.upgrade()

    assert migration.down_revision == "20260820_18"
    assert migration.EMBEDDING_MODEL_NAME == CATEGORY_EMBEDDING_MODEL
    assert {column.name for column in migration.EMBEDDING_METADATA_COLUMNS} == {
        "embedding_source_hash",
        "embedding_model_name",
        "embedding_dimension",
    }
    assert "embedding_generation = embedding_generation + 1" in migration.RESET_EMBEDDINGS_SQL
    assert any(
        name == "drop_table" and payload[0] == (migration.EMBEDDING_TABLE_NAME,)
        for name, payload in operations
    )
    assert operations[-1] == ("execute", migration.RESET_EMBEDDINGS_SQL)


def test_downgrade_recreates_empty_embedding_table_and_removes_feature_metadata(
    monkeypatch,
) -> None:
    migration, operations = _capture_operations(monkeypatch)

    migration.downgrade()

    assert operations[0][0] == "create_table"
    assert any(name == "create_index" for name, _ in operations)
    assert sum(name == "drop_column" for name, _ in operations) == 3
    assert operations[-1] == ("execute", migration.RESET_EMBEDDINGS_SQL)
