from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.domain.category_profile import (
    CategoryProfileData,
    CategorySemantic,
    CategorySemanticAspect,
    CategoryStatus,
    CategoryVectorType,
    build_category_embedding_sources,
)
from app.domain.product_profile import ProductProfileAspect


def _semantics() -> tuple[CategorySemantic, ...]:
    """构造一个类别完整的五类人工语义，内容模拟迁移后的编号聚合文本。"""
    return (
        CategorySemantic(
            aspect=CategorySemanticAspect.功能,
            content="1.多导联同步采集：同步记录多个导联的心电信号。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.用途,
            content=(
                "1.持续心电监测：连续观察患者心电变化。\n"
                "2.心率监测：识别异常心率。"
            ),
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.适用场景,
            content="1.ICU：用于重症监护病房。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.适用对象,
            content="1.患者：接受心电监护的人群。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.核心技术,
            content="1.十二导联 ECG：完成十二导联同步采集。",
        ),
    )


def _profile_data() -> CategoryProfileData:
    return CategoryProfileData(
        name="心电监护设备",
        category_level=1,
        definition="用于连续采集和分析患者心电信号的设备。",
        status=CategoryStatus.DONE,
        semantics=_semantics(),
    )


def test_category_semantics_use_the_same_five_aspects_as_product_profiles() -> None:
    """类别与 Product 均固定使用相同的五类中文语义面和顺序。"""
    assert tuple(item.value for item in CategorySemanticAspect) == tuple(
        item.value for item in ProductProfileAspect
    )


def test_category_semantic_rejects_legacy_split_fields_and_blank_content() -> None:
    """新契约只接受聚合 content，不能静默接收已删除的旧字段。"""
    with pytest.raises(ValidationError, match="feature_text"):
        CategorySemantic.model_validate(
            {
                "aspect": "功能",
                "content": "1.采集：采集信号。",
                "feature_text": "采集",
            }
        )

    with pytest.raises(ValidationError, match="blank"):
        CategorySemantic(aspect=CategorySemanticAspect.功能, content=" \n ")


def test_done_category_requires_exactly_one_semantic_row_for_each_aspect() -> None:
    """完成类别不能遗漏或重复五类语义，确保数据库一类一行的可观察契约。"""
    profile = _profile_data()

    assert len(profile.semantics) == len(CategorySemanticAspect)

    with pytest.raises(ValidationError, match="duplicate"):
        CategoryProfileData.model_validate(
            {
                **profile.model_dump(),
                "semantics": (*_semantics(), _semantics()[0]),
            }
        )

    with pytest.raises(ValidationError, match="missing"):
        CategoryProfileData.model_validate(
            {
                **profile.model_dump(),
                "semantics": _semantics()[:-1],
            }
        )


def test_category_embedding_sources_preserve_numbered_merged_content() -> None:
    """类别向量直接使用特征表 content，不能额外拼接方面标签。"""
    sources = build_category_embedding_sources(_profile_data())

    assert sources[CategoryVectorType.用途] == (
        "1.持续心电监测：连续观察患者心电变化。\n"
        "2.心率监测：识别异常心率。"
    )
    assert "1.十二导联 ECG：完成十二导联同步采集。" in sources[
        CategoryVectorType.综合画像
    ]
