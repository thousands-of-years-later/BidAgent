from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.infrastructure.db.repositories.bid_device_product_compliance_repository import (
    mark_product_compliance_stale_for_device_locked,
)


class _ScalarRows:
    """模拟 ``AsyncSession.scalars`` 的最小只读结果。"""

    def __init__(self, rows: tuple[object, ...]) -> None:
        self._rows = rows

    def all(self) -> list[object]:
        return list(self._rows)


class _RecordingSession:
    """记录 SQL，使测试验证失效操作的持久化契约而非数据库实现细节。"""

    def __init__(self, analysis_ids: tuple[object, ...]) -> None:
        self._analysis_ids = analysis_ids
        self.scalar_statements: list[object] = []
        self.execute_statements: list[object] = []

    async def scalars(self, statement: object) -> _ScalarRows:
        self.scalar_statements.append(statement)
        return _ScalarRows(self._analysis_ids)

    async def execute(self, statement: object) -> SimpleNamespace:
        self.execute_statements.append(statement)
        return SimpleNamespace(rowcount=len(self._analysis_ids))


def _postgresql_sql(statement: object) -> str:
    """将 SQL 统一为空格和小写，避免测试受格式换行影响。"""
    compiled = statement.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    )
    return " ".join(str(compiled).lower().split())


def test_stale_invalidation_revokes_active_product_tasks_and_generations() -> None:
    """上游改变后，旧 worker 必须因任务撤销和 generation 改变而失去写权。"""
    analysis_ids = (uuid4(), uuid4())
    session = _RecordingSession(analysis_ids)

    affected = asyncio.run(
        mark_product_compliance_stale_for_device_locked(
            session,  # type: ignore[arg-type]
            uuid4(),
            datetime(2026, 9, 3, tzinfo=UTC),
        )
    )

    assert affected == len(analysis_ids)
    assert len(session.scalar_statements) == 1
    assert "for update" in _postgresql_sql(session.scalar_statements[0])
    assert len(session.execute_statements) == 2

    task_sql = _postgresql_sql(session.execute_statements[0])
    assert "update bid_device_product_tasks" in task_sql
    assert "active=false" in task_sql.replace(" ", "")
    assert "status='completed'" in task_sql.replace(" ", "")
    assert "verdict='unknown'" in task_sql.replace(" ", "")
    assert "generation=(bid_device_product_tasks.generation + 1)" in task_sql
    assert "lease_owner=null" in task_sql.replace(" ", "")
    assert "lease_until=null" in task_sql.replace(" ", "")

    analysis_statement = session.execute_statements[1]
    analysis_sql = " ".join(
        str(analysis_statement.compile(dialect=postgresql.dialect())).lower().split()
    )
    analysis_values = {
        column.name: value for column, value in analysis_statement._values.items()
    }
    assert "update bid_device_product_compliance_analyses" in analysis_sql
    assert analysis_values["status"].value == "STALE"
    assert (
        str(analysis_values["generation"])
        == "bid_device_product_compliance_analyses.generation + :generation_1"
    )
