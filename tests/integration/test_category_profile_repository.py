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
    CategoryFeature,
    CategoryFeatureType,
    CategoryProfileData,
    CategoryStatus,
    CategoryVectorType,
    build_category_embedding_sources,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryBoundaryModel,
    ProductCategoryEmbeddingModel,
    ProductCategoryModel,
)
from app.infrastructure.db.repositories.category_profile_repository import (
    SqlAlchemyCategoryProfileRepository,
)
from app.shared.exceptions import InvalidCategoryProfileError


def _integration_tests_enabled() -> bool:
    return os.getenv("RUN_INTEGRATION_TESTS") == "1"


def _features(prefix: str) -> tuple[CategoryFeature, ...]:
    return (
        CategoryFeature(
            feature_type=CategoryFeatureType.用途,
            feature_text=f"{prefix}用途",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.适用场景,
            feature_text=f"{prefix}场景",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.适用对象,
            feature_text=f"{prefix}对象",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.功能,
            feature_text=f"{prefix}功能",
        ),
        CategoryFeature(
            feature_type=CategoryFeatureType.核心技术,
            feature_text=f"{prefix}技术",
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
        features=_features(name),
    )


@pytest.mark.skipif(
    not _integration_tests_enabled(),
    reason="Set RUN_INTEGRATION_TESTS=1 with migrated local PostgreSQL.",
)
def test_category_profile_repository_overwrites_latest_metadata() -> None:
    asyncio.run(_exercise_repository())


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

        async with session_factory() as session:
            repository = SqlAlchemyCategoryProfileRepository(session)
            boundary = await repository.save_boundary(
                CategoryBoundaryData(
                    category_a_id=root_id,
                    category_b_id=child_id,
                    key_difference="测试关键差异",
                    shared_features=("共有特征",),
                    category_a_features=("根类别特征",),
                    category_b_features=("子类别特征",),
                    status=BoundaryStatus.DONE,
                )
            )
            boundary_id = boundary.id
            loaded_boundary = await repository.get_boundary(root_id, child_id)
            assert loaded_boundary is not None
            assert loaded_boundary.id == boundary.id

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
                    select(ProductCategoryEmbeddingModel).where(
                        ProductCategoryEmbeddingModel.category_id == child_id
                    )
                )
            ).all()
            assert len(rows) == len(metadata)
            assert not hasattr(ProductCategoryEmbeddingModel, "embedding")
            assert not hasattr(ProductCategoryEmbeddingModel, "profile_version")
            assert not hasattr(ProductCategoryEmbeddingModel, "text_type")
            assert not hasattr(repository, "find_similar")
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
