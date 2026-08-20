from __future__ import annotations

import asyncio
import os
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.shared.config import get_settings
from app.domain.category_profile import (
    BoundaryStatus,
    CategoryBoundaryData,
    CategoryEmbeddingMetadata,
    CategoryEmbeddingStatus,
    CategorySemantic,
    CategorySemanticAspect,
    CategoryProfileData,
    CategoryStatus,
    CategoryVectorType,
    build_category_composite_profile,
    build_category_embedding_sources,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryBoundaryModel,
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)
from app.infrastructure.db.repositories.category_profile_repository import (
    SqlAlchemyCategoryProfileRepository,
)
from app.shared.exceptions import InvalidCategoryProfileError


def _integration_tests_enabled() -> bool:
    return os.getenv("RUN_INTEGRATION_TESTS") == "1"


def _semantics(prefix: str) -> tuple[CategorySemantic, ...]:
    return (
        CategorySemantic(
            aspect=CategorySemanticAspect.功能,
            content=f"1.{prefix}功能：{prefix}功能描述。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.用途,
            content=f"1.{prefix}用途：{prefix}用途描述。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.适用场景,
            content=f"1.{prefix}场景：{prefix}场景描述。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.适用对象,
            content=f"1.{prefix}对象：{prefix}对象描述。",
        ),
        CategorySemantic(
            aspect=CategorySemanticAspect.核心技术,
            content=f"1.{prefix}技术：{prefix}技术描述。",
        ),
    )


def _profile(
    name: str,
    *,
    level: int,
    parent_id: UUID | None = None,
    definition_suffix: str = "定义",
) -> CategoryProfileData:
    return CategoryProfileData(
        name=name,
        parent_id=parent_id,
        category_level=level,
        definition=f"{name}{definition_suffix}",
        keywords=(name,),
        search_boost_terms=(f"{name}增强词",),
        status=CategoryStatus.DONE,
        semantics=_semantics(name),
    )


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_category_profile_repository_overwrites_latest_metadata() -> None:
    asyncio.run(_exercise_repository())


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_incomplete_category_does_not_fabricate_composite_profile() -> None:
    asyncio.run(_exercise_incomplete_category_transition())


async def _exercise_incomplete_category_transition() -> None:
    """NOT_DONE 资料不完整时不造假，补齐定义和五类语义后自动生成第六行。"""
    engine = create_async_engine(get_settings().database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    category_id: UUID | None = None
    try:
        category_name = f"待完善类别-{uuid4().hex}"
        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            incomplete = await repository.create(
                CategoryProfileData(name=category_name, category_level=1)
            )
            category_id = incomplete.id
            feature_rows = (
                await session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == category_id
                    )
                )
            ).all()
            assert feature_rows == []

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            completed = await repository.update(
                category_id,
                _profile(category_name, level=1),
            )
            feature_rows = (
                await session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == category_id
                    )
                )
            ).all()
            assert len(feature_rows) == len(CategoryVectorType)
            composite_content = next(
                row.content
                for row in feature_rows
                if row.aspect == CategoryVectorType.综合画像.value
            )
            assert composite_content == build_category_composite_profile(
                completed.data
            )
    finally:
        if category_id is not None:
            async with session_factory() as session:
                async with session.begin():
                    await session.execute(
                        delete(ProductCategoryModel).where(
                            ProductCategoryModel.id == category_id
                        )
                    )
        await engine.dispose()


async def _exercise_repository() -> None:
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    root_id: UUID | None = None
    child_id: UUID | None = None
    boundary_id: UUID | None = None
    try:
        root_name = f"根类别-{uuid4().hex}"
        child_name = f"子类别-{uuid4().hex}"
        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            root = await repository.create(_profile(root_name, level=1))
            root_id = root.id

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            child = await repository.create(
                _profile(child_name, level=2, parent_id=root_id)
            )
            child_id = child.id
            assert child.embedding_status is CategoryEmbeddingStatus.NOT_DONE
            assert (await repository.get_by_name(child.name)).id == child.id
            feature_rows = (
                await session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == child.id
                    )
                )
            ).all()
            assert len(feature_rows) == len(CategoryVectorType)
            composite_rows = [
                row for row in feature_rows if row.aspect == CategoryVectorType.综合画像.value
            ]
            assert len(composite_rows) == 1
            assert composite_rows[0].content == build_category_composite_profile(
                child.data
            )

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            updated = await repository.update(
                child_id,
                _profile(
                    child_name,
                    level=2,
                    parent_id=root_id,
                    definition_suffix="更新定义",
                ),
            )
            assert updated.definition.endswith("更新定义")
            assert updated.embedding_status is CategoryEmbeddingStatus.NOT_DONE
            feature_rows = (
                await session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == child_id
                    )
                )
            ).all()
            assert len(feature_rows) == len(CategoryVectorType)
            composite_rows = [
                row for row in feature_rows if row.aspect == CategoryVectorType.综合画像.value
            ]
            assert len(composite_rows) == 1
            assert composite_rows[0].content == build_category_composite_profile(
                updated.data
            )

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            boundary = await repository.save_boundary(
                CategoryBoundaryData(
                    category_a_id=root_id,
                    category_b_id=child_id,
                    category_a_features=("根类别特征",),
                    category_b_features=("子类别特征",),
                    status=BoundaryStatus.DONE,
                )
            )
            boundary_id = boundary.id
            loaded_boundary = await repository.get_boundary(root_id, child_id)
            assert loaded_boundary is not None
            assert loaded_boundary.id == boundary.id
            assert loaded_boundary.category_a_features == boundary.category_a_features
            assert loaded_boundary.category_b_features == boundary.category_b_features

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            current = await repository.get_by_id(child_id)
            assert current is not None
            sources = build_category_embedding_sources(current.data)
            metadata = tuple(
                CategoryEmbeddingMetadata(
                    vector_type=vector_type,
                    source_text=source_text,
                )
                for vector_type, source_text in sources.items()
            )

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            await repository.mark_embedding_failed(child_id)

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            failed = await repository.get_by_id(child_id)
            assert failed is not None
            assert failed.embedding_status is CategoryEmbeddingStatus.NOT_DONE
            assert failed.embedding_error_code is not None

        tampered_metadata = tuple(
            CategoryEmbeddingMetadata(
                vector_type=item.vector_type,
                source_text=(
                    f"{item.source_text}（篡改）"
                    if item.vector_type is CategoryVectorType.综合画像
                    else item.source_text
                ),
            )
            for item in metadata
        )
        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            with pytest.raises(InvalidCategoryProfileError):
                await repository.replace_embedding_metadata(child_id, tampered_metadata)

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            ready = await repository.replace_embedding_metadata(child_id, metadata)
            assert ready.embedding_status is CategoryEmbeddingStatus.DONE
            rows = (
                await session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == child_id,
                        ProductCategoryFeatureModel.embedding_source_hash.is_not(None),
                    )
                )
            ).all()
            assert len(rows) == len(metadata)
            assert {
                row.aspect: row.content for row in rows
            } == {
                vector_type.value: source_text
                for vector_type, source_text in sources.items()
            }
            assert all(len(row.embedding_source_hash or "") == 64 for row in rows)
            assert all(row.embedding_model_name is not None for row in rows)
            assert all(row.embedding_dimension is not None for row in rows)
            assert not hasattr(repository, "find_similar")

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            await repository.mark_embedding_failed(child_id)

        async with session_factory() as session:
            rows = (
                await session.scalars(
                    select(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == child_id
                    )
                )
            ).all()
            assert all(row.embedding_source_hash is None for row in rows)
            assert all(row.embedding_model_name is None for row in rows)
            assert all(row.embedding_dimension is None for row in rows)
    finally:
        async with session_factory() as session:
            async with session.begin():
                if boundary_id is not None:
                    await session.execute(
                        delete(ProductCategoryBoundaryModel).where(
                            ProductCategoryBoundaryModel.id == boundary_id
                        )
                    )
                if child_id is not None:
                    await session.execute(
                        delete(ProductCategoryModel).where(
                            ProductCategoryModel.id == child_id
                        )
                    )
                if root_id is not None:
                    await session.execute(
                        delete(ProductCategoryModel).where(
                            ProductCategoryModel.id == root_id
                        )
                    )
        await engine.dispose()
