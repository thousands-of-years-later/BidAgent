from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.shared.config import get_settings


INTEGRATION_TEST_ENABLE_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
ENABLED_ENVIRONMENT_VALUE = "1"
EXPECTED_ALEMBIC_VERSION = "20260820_20"
EXPECTED_STATUS_VALUE = "NOT_DONE"
EXPECTED_CATEGORY_COUNT = 7
EXPECTED_CATEGORY_NAMES = frozenset(
    {
        "心电采集终端",
        "动态监测设备与系统",
        "AI智能心电分析",
        "心电信息化网络平台",
        "急救与临床中心解决方案",
        "远程医疗服务体系",
        "心电数据服务与运营平台",
    }
)

DATABASE_VERSION_SQL = text("SELECT version_num FROM alembic_version")
CATEGORY_STATUS_SQL = text(
    """
    SELECT name, status, embedding_status
    FROM product_categories
    ORDER BY name
    """
)


def _integration_tests_enabled() -> bool:
    """只有显式指定本地集成环境时才连接实际 PostgreSQL。"""
    return (
        os.getenv(INTEGRATION_TEST_ENABLE_ENVIRONMENT_VARIABLE)
        == ENABLED_ENVIRONMENT_VALUE
    )


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with the migrated local PostgreSQL.",
)
def test_database_uses_current_two_value_status_contract() -> None:
    """当前库必须与领域的 DONE/NOT_DONE 枚举以及七大类数据一致。"""
    asyncio.run(_assert_current_database_status_contract())


async def _assert_current_database_status_contract() -> None:
    """从外部可见数据库状态验证迁移版本、类别数量和两个状态字段。"""
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as connection:
            version = await connection.scalar(DATABASE_VERSION_SQL)
            rows = (
                await connection.execute(CATEGORY_STATUS_SQL)
            ).mappings().all()
    finally:
        await engine.dispose()

    assert version == EXPECTED_ALEMBIC_VERSION
    assert len(rows) == EXPECTED_CATEGORY_COUNT
    assert {row["name"] for row in rows} == EXPECTED_CATEGORY_NAMES
    assert all(row["status"] == EXPECTED_STATUS_VALUE for row in rows)
    assert all(row["embedding_status"] == EXPECTED_STATUS_VALUE for row in rows)
