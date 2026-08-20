from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.shared.config import get_settings


INTEGRATION_TEST_ENABLE_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
ENABLED_ENVIRONMENT_VALUE = "1"
DOCUMENT_PATH = Path("doc/7个类的易混类别边界.md")
EXPECTED_BOUNDARY_COUNT = 9
BOUNDARY_HEADING_PATTERN = re.compile(
    r"^##\s+\*\*3\.\d+\s+(.+?)\s+↔\s+(.+?)\*\*$"
)
FEATURE_ROW_PATTERN = re.compile(r"^(category_[ab]_features)：\[(.*?)\]$")
BOUNDARY_COLUMNS_SQL = text(
    """
    SELECT column_name
    FROM information_schema.columns
    WHERE table_schema = current_schema()
      AND table_name = 'product_category_boundaries'
    ORDER BY ordinal_position
    """
)
BOUNDARY_ROWS_SQL = text(
    """
    SELECT
        category_a.id AS category_a_id,
        category_a.name AS category_a_name,
        category_b.id AS category_b_id,
        category_b.name AS category_b_name,
        boundaries.category_a_features,
        boundaries.category_b_features,
        boundaries.status
    FROM product_category_boundaries AS boundaries
    INNER JOIN product_categories AS category_a
        ON category_a.id = boundaries.category_a_id
    INNER JOIN product_categories AS category_b
        ON category_b.id = boundaries.category_b_id
    """
)


def _integration_tests_enabled() -> bool:
    """仅在显式指定时连接本地 PostgreSQL，避免单元测试污染真实数据。"""
    return (
        os.getenv(INTEGRATION_TEST_ENABLE_ENVIRONMENT_VARIABLE)
        == ENABLED_ENVIRONMENT_VALUE
    )


def _expected_boundaries_from_document() -> dict[frozenset[str], dict[str, tuple[str, ...]]]:
    """解析附件的 9 个名称对及两侧以中文分号分隔的完整特征数组。"""
    expected: dict[frozenset[str], dict[str, tuple[str, ...]]] = {}
    category_a_name: str | None = None
    category_b_name: str | None = None
    features: dict[str, tuple[str, ...]] = {}

    def commit_current_boundary() -> None:
        if category_a_name is None or category_b_name is None:
            return
        if set(features) != {"category_a_features", "category_b_features"}:
            raise ValueError("boundary document has incomplete feature rows")
        pair = frozenset((category_a_name, category_b_name))
        if len(pair) != 2 or pair in expected:
            raise ValueError("boundary document has duplicate or invalid category pair")
        expected[pair] = {
            category_a_name: features["category_a_features"],
            category_b_name: features["category_b_features"],
        }

    for raw_line in DOCUMENT_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        heading = BOUNDARY_HEADING_PATTERN.match(line)
        if heading is not None:
            commit_current_boundary()
            category_a_name, category_b_name = (
                value.strip() for value in heading.groups()
            )
            features = {}
            continue

        feature_row = FEATURE_ROW_PATTERN.match(line)
        if feature_row is not None:
            field_name, raw_features = feature_row.groups()
            values = tuple(value.strip() for value in raw_features.split("；"))
            if not values or any(not value for value in values):
                raise ValueError("boundary document has blank feature item")
            features[field_name] = values

    commit_current_boundary()
    return expected


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with the migrated local PostgreSQL.",
)
def test_database_boundaries_exactly_match_the_document() -> None:
    """边界表只能保留两侧特征，且 9 个类别对须逐项等于附件。"""
    asyncio.run(_assert_database_boundaries_match_document())


async def _assert_database_boundaries_match_document() -> None:
    """兼容 UUID 规范排序，按类别名称核对文档两侧特征归属。"""
    expected = _expected_boundaries_from_document()
    assert len(expected) == EXPECTED_BOUNDARY_COUNT

    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as connection:
            columns = (await connection.scalars(BOUNDARY_COLUMNS_SQL)).all()
            rows = (await connection.execute(BOUNDARY_ROWS_SQL)).mappings().all()
    finally:
        await engine.dispose()

    assert columns == [
        "id",
        "category_a_id",
        "category_b_id",
        "category_a_features",
        "category_b_features",
        "status",
        "created_at",
        "updated_at",
    ]
    assert len(rows) == EXPECTED_BOUNDARY_COUNT

    actual: dict[frozenset[str], dict[str, tuple[str, ...]]] = {}
    for row in rows:
        category_a_id = UUID(str(row["category_a_id"]))
        category_b_id = UUID(str(row["category_b_id"]))
        assert category_a_id.int < category_b_id.int
        assert row["status"] == "DONE"
        pair = frozenset((row["category_a_name"], row["category_b_name"]))
        assert pair not in actual
        actual[pair] = {
            row["category_a_name"]: tuple(row["category_a_features"]),
            row["category_b_name"]: tuple(row["category_b_features"]),
        }

    assert actual == expected
