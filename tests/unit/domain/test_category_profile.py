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
    CategoryFeature,
    CategoryFeatureType,
    CategoryProfileData,
    CategoryStatus,
    CategoryVectorType,
    build_category_embedding_sources,
    validate_complete_embedding_metadata_set,
)


def _active_features() -> tuple[CategoryFeature, ...]:
    return (
        CategoryFeature(
            feature_type=CategoryFeatureType.用途,
            feature_text="持续心电监测",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.用途,
            feature_text="心率监测",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.适用场景,
            feature_text="ICU",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.适用对象,
            feature_text="患者",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.功能,
            feature_text="ECG 信号采集",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.核心技术,
            feature_text="12 导联 ECG",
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
        features=_active_features(),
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

    incomplete_features = tuple(
        feature
        for feature in _active_features()
        if feature.feature_type is not CategoryFeatureType.核心技术
    )
    with pytest.raises(ValidationError, match="核心技术"):
        CategoryProfileData(
            name="缺少技术特征",
            category_level=1,
            definition="定义",
            status=CategoryStatus.DONE,
            features=incomplete_features,
        )


def test_category_profile_type_contract_is_fully_chinese() -> None:
    """画像类型的代码标识和值都必须使用统一中文，不接受旧英文业务值。"""
    assert tuple(CategoryFeatureType) == (
        CategoryFeatureType.用途,
        CategoryFeatureType.适用场景,
        CategoryFeatureType.适用对象,
        CategoryFeatureType.功能,
        CategoryFeatureType.核心技术,
    )
    assert tuple(item.value for item in CategoryFeatureType) == (
        "用途",
        "适用场景",
        "适用对象",
        "功能",
        "核心技术",
    )
    assert tuple(CategoryVectorType) == (
        CategoryVectorType.用途,
        CategoryVectorType.适用场景,
        CategoryVectorType.适用对象,
        CategoryVectorType.功能,
        CategoryVectorType.核心技术,
        CategoryVectorType.综合画像,
    )
    assert tuple(item.value for item in CategoryVectorType) == (
        "用途",
        "适用场景",
        "适用对象",
        "功能",
        "核心技术",
        "综合画像",
    )

    with pytest.raises(ValidationError):
        CategoryFeature(feature_type="PURPOSE", feature_text="旧值不再合法")


def test_feature_rejects_removed_weight_field() -> None:
    """旧调用方传入权重时必须获得校验错误，不能被静默忽略。"""
    with pytest.raises(ValidationError):
        CategoryFeature(
            feature_type=CategoryFeatureType.功能,
            feature_text="测试特征",
            weight="0.8",
        )


def test_feature_rejects_rule_types_and_normalized_duplicates() -> None:
    with pytest.raises(ValidationError):
        CategoryFeature(feature_type="NEGATIVE", feature_text="不是语义特征")

    with pytest.raises(ValidationError, match="unique after normalization"):
        CategoryProfileData(
            name="重复特征类别",
            category_level=1,
            definition="定义",
            features=(
                CategoryFeature(
                    feature_type=CategoryFeatureType.用途,
                    feature_text=" ECG   监测 ",
                ),
                CategoryFeature(
                    feature_type=CategoryFeatureType.用途,
                    feature_text="ecg 监测",
                ),
            ),
        )


def test_embedding_sources_are_deterministic_without_removed_identity_fields() -> None:
    profile = _profile_data()

    sources = build_category_embedding_sources(profile)

    assert set(sources) == set(CategoryVectorType)
    assert sources[CategoryVectorType.用途].index("心率监测") < sources[
        CategoryVectorType.用途
    ].index("持续心电监测")
    assert sources[CategoryVectorType.用途].startswith("用途：")
    assert sources[CategoryVectorType.适用场景] == "适用场景：ICU"
    assert sources[CategoryVectorType.适用对象] == "适用对象：患者"
    assert sources[CategoryVectorType.功能] == "功能：ECG 信号采集"
    assert sources[CategoryVectorType.核心技术] == "核心技术：12 导联 ECG"
    assert "心电监护设备" in sources[CategoryVectorType.综合画像]
    assert "患者" in sources[CategoryVectorType.综合画像]
    assert sources == build_category_embedding_sources(profile)


def test_boundary_pair_is_canonical_and_has_no_decision_rule_fields() -> None:
    high_id = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    low_id = UUID("00000000-0000-0000-0000-000000000001")

    boundary = CategoryBoundaryData(
        category_a_id=high_id,
        category_b_id=low_id,
        key_difference="监护与诊断",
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
                "similarity_reason": "都采集 ECG",
                "category_a_decision_rules": ["规则"],
                "category_b_decision_rules": ["规则"],
            }
        )

    with pytest.raises(ValidationError, match="distinct"):
        CategoryBoundaryData(
            category_a_id=low_id,
            category_b_id=low_id,
            key_difference="非法",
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
