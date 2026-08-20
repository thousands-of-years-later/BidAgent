from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from app.domain.category_profile import (
    CATEGORY_EMBEDDING_DIMENSION,
    CATEGORY_EMBEDDING_MODEL,
    BoundaryStatus,
    CategoryBoundaryData,
    CategoryEmbeddingMetadata,
    CategoryEmbeddingSource,
    CategorySemantic,
    CategorySemanticAspect,
    CategoryProfileData,
    CategoryStatus,
    CategoryVectorType,
    build_category_composite_profile,
    build_category_embedding_sources,
    validate_complete_embedding_source_set,
    validate_complete_embedding_metadata_set,
)


def _active_semantics() -> tuple[CategorySemantic, ...]:
    return (
        CategorySemantic(
            aspect=CategorySemanticAspect.功能,
            content="1.ECG 信号采集：采集患者心电信号。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.用途,
            content="1.持续心电监测：连续观察患者心电变化。\n2.心率监测：识别异常心率。",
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
            content="1.12 导联 ECG：完成十二导联同步采集。",
        ),
    )


def _profile_data() -> CategoryProfileData:
    return CategoryProfileData(
        name=" 心电监护设备 ",
        category_level=1,
        definition=" 用于连续采集和分析患者心电信号的设备。 ",
        keywords=(" ECG ", "ecg", "心电"),
        search_boost_terms=(" 连续监护 ",),
        status=CategoryStatus.DONE,
        semantics=_active_semantics(),
    )


def test_profile_only_accepts_latest_manual_category_fields() -> None:
    profile = _profile_data()

    assert profile.name == "心电监护设备"
    assert profile.keywords == ("ecg", "心电")

    with pytest.raises(ValidationError):
        CategoryProfileData.model_validate(
            {
                **profile.model_dump(mode="python"),
                "code": "ECG_MONITOR",
                "aliases": ["ECG Monitor"],
                "core_concept": "持续 ECG 监护",
                "source_type": "MANUAL",
                "profile_version": 1,
            }
        )


def test_profile_rejects_removed_examples_field() -> None:
    """旧调用方提交 examples 时必须得到明确校验错误，避免数据被静默丢弃。"""
    with pytest.raises(ValidationError, match="examples"):
        CategoryProfileData.model_validate(
            {
                **_profile_data().model_dump(mode="python"),
                "examples": {"positive": []},
            }
        )

    incomplete_semantics = tuple(
        semantic
        for semantic in _active_semantics()
        if semantic.aspect is not CategorySemanticAspect.核心技术
    )
    with pytest.raises(ValidationError, match="核心技术"):
        CategoryProfileData(
            name="缺少技术特征",
            category_level=1,
            definition="定义",
            status=CategoryStatus.DONE,
            semantics=incomplete_semantics,
        )


def test_category_profile_type_contract_is_fully_chinese() -> None:
    """画像类型的代码标识和值都必须使用统一中文，不接受旧英文业务值。"""
    assert tuple(CategorySemanticAspect) == (
        CategorySemanticAspect.功能,
        CategorySemanticAspect.用途,
        CategorySemanticAspect.适用场景,
        CategorySemanticAspect.适用对象,
        CategorySemanticAspect.核心技术,
    )
    assert tuple(item.value for item in CategorySemanticAspect) == (
        "功能",
        "用途",
        "适用场景",
        "适用对象",
        "核心技术",
    )
    assert tuple(CategoryVectorType) == (
        CategoryVectorType.功能,
        CategoryVectorType.用途,
        CategoryVectorType.适用场景,
        CategoryVectorType.适用对象,
        CategoryVectorType.核心技术,
        CategoryVectorType.综合画像,
    )
    assert tuple(item.value for item in CategoryVectorType) == (
        "功能",
        "用途",
        "适用场景",
        "适用对象",
        "核心技术",
        "综合画像",
    )

    with pytest.raises(ValidationError):
        CategorySemantic(aspect="PURPOSE", content="1.旧值：不再合法。")


def test_feature_rejects_removed_weight_field() -> None:
    """旧调用方传入权重时必须获得校验错误，不能被静默忽略。"""
    with pytest.raises(ValidationError):
        CategorySemantic(
            aspect=CategorySemanticAspect.功能,
            content="1.测试特征：用于测试。",
            weight="0.8",
        )


def test_feature_rejects_rule_types_and_normalized_duplicates() -> None:
    with pytest.raises(ValidationError):
        CategorySemantic(aspect="NEGATIVE", content="1.不是语义特征：测试。")

    with pytest.raises(ValidationError, match="duplicate"):
        CategoryProfileData(
            name="重复特征类别",
            category_level=1,
            definition="定义",
            semantics=(
                CategorySemantic(
                    aspect=CategorySemanticAspect.用途,
                    content="1.ECG 监测：持续观察。",
                ),
                CategorySemantic(
                    aspect=CategorySemanticAspect.用途,
                    content="1.ecg 监测：重复方面。",
                ),
            ),
        )


def test_embedding_sources_are_deterministic_without_removed_identity_fields() -> None:
    profile = _profile_data()

    sources = build_category_embedding_sources(profile)

    assert set(sources) == set(CategoryVectorType)
    assert sources[CategoryVectorType.用途].startswith("1.持续心电监测：")
    assert sources[CategoryVectorType.适用场景] == "1.ICU：用于重症监护病房。"
    assert sources[CategoryVectorType.适用对象] == "1.患者：接受心电监护的人群。"
    assert sources[CategoryVectorType.功能] == "1.ECG 信号采集：采集患者心电信号。"
    assert sources[CategoryVectorType.核心技术] == "1.12 导联 ECG：完成十二导联同步采集。"
    assert "心电监护设备" in sources[CategoryVectorType.综合画像]
    assert "患者" in sources[CategoryVectorType.综合画像]
    assert sources == build_category_embedding_sources(profile)


def test_embedding_source_set_requires_exactly_six_feature_rows() -> None:
    """工作线程只能接收来自特征表的完整六类当前内容。"""
    sources = tuple(
        CategoryEmbeddingSource(vector_type=vector_type, content=content)
        for vector_type, content in build_category_embedding_sources(
            _profile_data()
        ).items()
    )

    validated = validate_complete_embedding_source_set(sources)

    assert tuple(item.vector_type for item in validated) == tuple(CategoryVectorType)
    assert validated[0].content == _active_semantics()[0].content

    with pytest.raises(ValueError, match="complete"):
        validate_complete_embedding_source_set(sources[:-1])

    with pytest.raises(ValueError, match="duplicate"):
        validate_complete_embedding_source_set((*sources, sources[0]))

    with pytest.raises(ValidationError, match="surrounding"):
        CategoryEmbeddingSource(
            vector_type=CategoryVectorType.功能,
            content=" 1.带首尾空白：不能静默改变数据库原文。 ",
        )


def test_composite_profile_uses_the_requested_category_summary_format() -> None:
    """综合画像必须按用户约定汇总类名、概述和固定顺序的五类语义。"""
    profile = _profile_data()

    composite_profile = build_category_composite_profile(profile)

    assert composite_profile == (
        "类名：心电监护设备\n"
        "概述：用于连续采集和分析患者心电信号的设备。\n"
        "5类语义画像：\n"
        "功能：\n1.ECG 信号采集：采集患者心电信号。\n"
        "用途：\n1.持续心电监测：连续观察患者心电变化。\n"
        "2.心率监测：识别异常心率。\n"
        "适用场景：\n1.ICU：用于重症监护病房。\n"
        "适用对象：\n1.患者：接受心电监护的人群。\n"
        "核心技术：\n1.12 导联 ECG：完成十二导联同步采集。"
    )
    assert (
        build_category_embedding_sources(profile)[CategoryVectorType.综合画像]
        == composite_profile
    )


def test_composite_profile_rejects_incomplete_category_facts() -> None:
    """定义或五类事实不完整时不得生成看似完整的综合画像。"""
    with pytest.raises(ValueError, match="definition"):
        build_category_composite_profile(
            CategoryProfileData(
                name="未完成类别",
                category_level=1,
                semantics=_active_semantics(),
            )
        )

    with pytest.raises(ValueError, match="核心技术"):
        build_category_composite_profile(
            CategoryProfileData(
                name="缺少技术类别",
                category_level=1,
                definition="尚未完成全部语义。",
                semantics=_active_semantics()[:-1],
            )
        )


def test_boundary_pair_is_canonical_and_rejects_removed_summary_fields() -> None:
    high_id = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    low_id = UUID("00000000-0000-0000-0000-000000000001")

    boundary = CategoryBoundaryData(
        category_a_id=high_id,
        category_b_id=low_id,
        category_a_features=("持续监护",),
        category_b_features=("静态诊断",),
        status=BoundaryStatus.DONE,
    )

    assert boundary.category_a_id == low_id
    assert boundary.category_b_id == high_id
    assert boundary.category_a_features == ("静态诊断",)
    assert boundary.category_b_features == ("持续监护",)

    with pytest.raises(ValidationError):
        CategoryBoundaryData.model_validate(
            {
                **boundary.model_dump(mode="python"),
                "key_difference": "已删除的关键差异",
                "key_defference": "拼写错误的已删除字段",
                "shared_features": ["已删除的共有特征"],
            }
        )

    with pytest.raises(ValidationError, match="distinct"):
        CategoryBoundaryData(
            category_a_id=low_id,
            category_b_id=low_id,
        )


def test_embedding_metadata_has_no_postgresql_vector_payload() -> None:
    sources = build_category_embedding_sources(_profile_data())
    metadata = tuple(
        CategoryEmbeddingMetadata(vector_type=vector_type, source_text=source_text)
        for vector_type, source_text in sources.items()
    )

    validated = validate_complete_embedding_metadata_set(metadata)

    assert len(validated) == len(CategoryVectorType)
    assert all(item.model_name == CATEGORY_EMBEDDING_MODEL for item in validated)
    assert all(item.dimension == CATEGORY_EMBEDDING_DIMENSION for item in validated)
    assert all(len(item.source_hash) == 64 for item in validated)

    with pytest.raises(ValidationError):
        CategoryEmbeddingMetadata.model_validate(
            {
                "vector_type": CategoryVectorType.综合画像,
                "source_text": "不应保存向量",
                "embedding": [0.0],
                "profile_version": 1,
                "text_type": "DOCUMENT",
            }
        )

    with pytest.raises(ValidationError, match="1024"):
        CategoryEmbeddingMetadata(
            vector_type=CategoryVectorType.综合画像,
            source_text="维度不匹配",
            dimension=CATEGORY_EMBEDDING_DIMENSION - 1,
        )

    with pytest.raises(ValueError, match="complete"):
        validate_complete_embedding_metadata_set(metadata[:-1])
