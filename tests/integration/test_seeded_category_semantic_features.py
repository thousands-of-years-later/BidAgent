from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path

import pytest
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.shared.config import get_settings


INTEGRATION_TEST_ENABLE_ENVIRONMENT_VARIABLE = "RUN_INTEGRATION_TESTS"
ENABLED_ENVIRONMENT_VALUE = "1"
DOCUMENT_PATH = Path("doc/7大类语义特征.md")
EXPECTED_CATEGORY_COUNT = 7
EXPECTED_SEMANTIC_COUNT = EXPECTED_CATEGORY_COUNT * 5
EXPECTED_STORED_FEATURE_COUNT = EXPECTED_CATEGORY_COUNT * 6
COMPOSITE_ASPECT = "综合画像"
SEMANTIC_ASPECT_ORDER = ("功能", "用途", "适用场景", "适用对象", "核心技术")
CATEGORY_HEADING_PATTERN = re.compile(r"^##\s+(.+?)$")
SEMANTIC_ROW_PATTERN = re.compile(
    r"^\|\s*(功能|用途|适用场景|适用对象|核心技术)\s*\|\s*(.*?)\s*\|$"
)

CATEGORY_FEATURE_SQL = text(
    """
    SELECT
        categories.name AS category_name,
        categories.definition,
        features.aspect,
        features.content
    FROM product_categories AS categories
    INNER JOIN product_category_features AS features
        ON features.category_id = categories.id
    WHERE categories.name IN :category_names
    """
).bindparams(bindparam("category_names", expanding=True))


def _integration_tests_enabled() -> bool:
    """仅在显式指定时连接本地 PostgreSQL，避免单元测试污染真实数据。"""
    return (
        os.getenv(INTEGRATION_TEST_ENABLE_ENVIRONMENT_VARIABLE)
        == ENABLED_ENVIRONMENT_VALUE
    )


def _expected_semantics_from_document() -> set[tuple[str, str, str]]:
    """解析聚合语义 Markdown，保留类别、方面和编号内容的完整事实。"""
    current_category: str | None = None
    expected_semantics: set[tuple[str, str, str]] = set()

    for raw_line in DOCUMENT_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        category_match = CATEGORY_HEADING_PATTERN.match(line)
        if category_match is not None:
            current_category = category_match.group(1).strip()
            continue

        semantic_match = SEMANTIC_ROW_PATTERN.match(line)
        if semantic_match is None:
            continue
        if current_category is None:
            raise ValueError("semantic row appears before its category heading")

        aspect, content = semantic_match.groups()
        expected_semantics.add(
            (
                current_category,
                aspect.strip(),
                content.strip().replace("<br>", "\n"),
            )
        )

    return expected_semantics


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with the migrated local PostgreSQL.",
)
def test_database_semantics_exactly_match_the_seven_category_document() -> None:
    """数据库须完整、逐字保存文档定义的七类五方面聚合语义。"""
    asyncio.run(_assert_database_semantics_match_document())


async def _assert_database_semantics_match_document() -> None:
    """逐字核对五类人工语义及由类别定义确定性生成的综合画像。"""
    expected_semantics = _expected_semantics_from_document()
    expected_category_names = {item[0] for item in expected_semantics}

    assert len(expected_category_names) == EXPECTED_CATEGORY_COUNT
    assert len(expected_semantics) == EXPECTED_SEMANTIC_COUNT

    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(
                CATEGORY_FEATURE_SQL,
                {"category_names": sorted(expected_category_names)},
            )
            rows = result.all()
            actual_semantics = {
                (
                    row.category_name,
                    row.aspect,
                    row.content,
                )
                for row in rows
                if row.aspect != COMPOSITE_ASPECT
            }
            actual_composites = {
                row.category_name: row.content
                for row in rows
                if row.aspect == COMPOSITE_ASPECT
            }
            category_definitions = {
                row.category_name: row.definition for row in rows
            }
    finally:
        await engine.dispose()

    assert actual_semantics == expected_semantics
    assert len(rows) == EXPECTED_STORED_FEATURE_COUNT
    assert set(actual_composites) == expected_category_names

    semantics_by_category = {
        category_name: {
            aspect: content
            for item_category_name, aspect, content in expected_semantics
            if item_category_name == category_name
        }
        for category_name in expected_category_names
    }
    expected_composites = {
        category_name: "\n".join(
            (
                f"类名：{category_name}",
                f"概述：{category_definitions[category_name]}",
                "5类语义画像：",
                *(
                    f"{aspect}：\n{semantics_by_category[category_name][aspect]}"
                    for aspect in SEMANTIC_ASPECT_ORDER
                ),
            )
        )
        for category_name in expected_category_names
    }
    assert actual_composites == expected_composites
