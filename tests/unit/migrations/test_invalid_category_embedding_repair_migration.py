from __future__ import annotations

import importlib


def test_invalid_category_repair_marks_only_incomplete_active_dirty_rows_failed(
    monkeypatch,
) -> None:
    migration = importlib.import_module(
        "migrations.versions.20260810_10_fail_invalid_category_embeddings"
    )
    statements: list[str] = []
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda statement: statements.append(str(statement)),
    )

    migration.upgrade()

    executed_sql = "\n".join(statements)
    assert migration.down_revision == "20260810_09"
    assert "c.status = 'ACTIVE'" in executed_sql
    assert "c.embedding_status = 'DIRTY'" in executed_sql
    assert "embedding_status = 'FAILED'" in executed_sql
    assert "embedding_lease_owner = NULL" in executed_sql
    assert "embedding_lease_until = NULL" in executed_sql
    assert "用途" in executed_sql
    assert "适用场景" in executed_sql
    assert "适用对象" in executed_sql
    assert "功能" in executed_sql
    assert "核心技术" in executed_sql
