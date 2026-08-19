from __future__ import annotations

import importlib


MIGRATION_MODULE = "migrations.versions.20260811_12_localize_category_profile_types"


def _capture_operations(monkeypatch):
    migration = importlib.import_module(MIGRATION_MODULE)
    dropped: list[tuple[str, str, str | None]] = []
    created: list[tuple[str, str, str]] = []
    statements: list[str] = []
    monkeypatch.setattr(
        migration.op,
        "drop_constraint",
        lambda name, table_name, type_=None: dropped.append(
            (name, table_name, type_)
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "create_check_constraint",
        lambda name, table_name, condition: created.append(
            (name, table_name, str(condition))
        ),
    )
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: statements.append(str(statement)),
    )
    return migration, dropped, created, statements


def test_upgrade_localizes_types_and_invalidates_derived_embeddings(monkeypatch) -> None:
    migration, dropped, created, statements = _capture_operations(monkeypatch)

    migration.upgrade()

    executed_sql = "\n".join(statements)
    assert migration.down_revision == "20260811_11"
    assert (
        "ck_product_category_features_type",
        "product_category_features",
        "check",
    ) in dropped
    assert (
        "ck_product_category_embeddings_type",
        "product_category_embeddings",
        "check",
    ) in dropped
    assert "WHEN 'PURPOSE' THEN '用途'" in executed_sql
    assert "WHEN 'SCENARIO' THEN '适用场景'" in executed_sql
    assert "WHEN 'TARGET_OBJECT' THEN '适用对象'" in executed_sql
    assert "WHEN 'FUNCTION' THEN '功能'" in executed_sql
    assert "WHEN 'TECHNOLOGY' THEN '核心技术'" in executed_sql
    assert "DELETE FROM product_category_embeddings" in executed_sql
    assert "embedding_generation = embedding_generation + 1" in executed_sql
    assert "embedding_lease_owner = NULL" in executed_sql
    assert "embedding_lease_until = NULL" in executed_sql
    assert "'适用对象'" in executed_sql
    assert (
        "ck_product_category_features_type",
        "product_category_features",
        "feature_type IN ('用途', '适用场景', '适用对象', '功能', '核心技术')",
    ) in created
    assert (
        "ck_product_category_embeddings_type",
        "product_category_embeddings",
        "vector_type IN ('用途', '适用场景', '适用对象', '功能', '核心技术', '综合画像')",
    ) in created


def test_downgrade_restores_legacy_types_and_requeues_embeddings(monkeypatch) -> None:
    migration, dropped, created, statements = _capture_operations(monkeypatch)

    migration.downgrade()

    executed_sql = "\n".join(statements)
    assert "WHEN '用途' THEN 'PURPOSE'" in executed_sql
    assert "WHEN '适用场景' THEN 'SCENARIO'" in executed_sql
    assert "WHEN '适用对象' THEN 'TARGET_OBJECT'" in executed_sql
    assert "WHEN '功能' THEN 'FUNCTION'" in executed_sql
    assert "WHEN '核心技术' THEN 'TECHNOLOGY'" in executed_sql
    assert "DELETE FROM product_category_embeddings" in executed_sql
    assert "embedding_generation = embedding_generation + 1" in executed_sql
    assert len(dropped) == 2
    assert (
        "ck_product_category_features_type",
        "product_category_features",
        "feature_type IN ('PURPOSE', 'SCENARIO', 'TARGET_OBJECT', 'FUNCTION', 'TECHNOLOGY')",
    ) in created
    assert (
        "ck_product_category_embeddings_type",
        "product_category_embeddings",
        "vector_type IN ('IDENTITY', 'PURPOSE', 'FUNCTION', 'TECHNOLOGY', 'SCENARIO', 'FULL_PROFILE')",
    ) in created
