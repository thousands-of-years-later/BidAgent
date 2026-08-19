from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select, update as sql_update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import ValidationError

from app.domain.category_profile import (
    BoundaryStatus,
    CategoryBoundary,
    CategoryBoundaryData,
    CategoryEmbeddingMetadata,
    CategoryEmbeddingStatus,
    CategoryFeature,
    CategoryFeatureType,
    CategoryProfile,
    CategoryProfileData,
    CategoryStatus,
    build_category_embedding_sources,
    normalize_category_text,
    validate_complete_embedding_metadata_set,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryBoundaryModel,
    ProductCategoryEmbeddingModel,
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)
from app.domain.vector_index import CategoryEmbeddingWorkItem
from app.shared.exceptions import InvalidCategoryProfileError, PersistenceError
from app.shared.constants import (
    EMBEDDING_GENERATION_INCREMENT,
    EMBEDDING_LEASE_OWNER_MAX_LENGTH,
    INITIAL_EMBEDDING_GENERATION,
)


CATEGORY_LEVEL_INCREMENT = 1
CATEGORY_EMBEDDING_PERMANENT_FAILURE_ERROR_CODE = "CATEGORY_EMBEDDING_PERMANENT_FAILURE"


class SqlAlchemyCategoryProfileRepository:
    """以短事务保存人工类别最新数据和 Elasticsearch 向量元数据。"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        now: Callable[[], datetime] | None = None,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._session = session
        self._now = now or (lambda: datetime.now(UTC))
        self._new_id = new_id

    async def create(self, data: CategoryProfileData) -> CategoryProfile:
        """在一个事务中创建类别主体和全部当前语义特征。"""
        category_id = self._new_id()
        timestamp = self._now()
        try:
            async with self._session.begin():
                await self._validate_parent(data, category_id=category_id)
                model = ProductCategoryModel(
                    id=category_id,
                    embedding_status=(
                        CategoryEmbeddingStatus.NOT_DONE.value
                        if data.status is CategoryStatus.DONE
                        else CategoryEmbeddingStatus.DONE.value
                    ),
                    embedding_error_code=None,
                    embedding_generation=INITIAL_EMBEDDING_GENERATION,
                    embedding_lease_owner=None,
                    embedding_lease_until=None,
                    created_at=timestamp,
                    updated_at=timestamp,
                    **self._category_values(data),
                )
                self._session.add(model)
                # 主表必须先 flush，后续批量特征写入才能满足外键约束。
                await self._session.flush()
                self._session.add_all(
                    self._feature_models(category_id, data.features, timestamp)
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category profile creation failed") from error
        return self._to_profile(model, data.features)

    async def get_by_id(self, category_id: UUID) -> CategoryProfile | None:
        """按主键读取类别当前快照及其当前语义特征。"""
        return await self._get_one(ProductCategoryModel.id == category_id)

    async def get_by_name(self, name: str) -> CategoryProfile | None:
        """按规范化类别名称读取；名称是替代已删除 code 的唯一人工标识。"""
        normalized_name = normalize_category_text(name)
        if not normalized_name:
            raise ValueError("category name must not be blank")
        return await self._get_one(ProductCategoryModel.name == normalized_name)

    async def update(
        self,
        category_id: UUID,
        data: CategoryProfileData,
    ) -> CategoryProfile:
        """锁定后整体覆盖类别与特征，并使 Elasticsearch 元数据进入待重建状态。"""
        timestamp = self._now()
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryModel)
                    .where(ProductCategoryModel.id == category_id)
                    .with_for_update()
                )
                if model is None:
                    raise InvalidCategoryProfileError("Category does not exist")
                await self._validate_parent(data, category_id=category_id)
                for key, value in self._category_values(data).items():
                    setattr(model, key, value)
                model.embedding_status = CategoryEmbeddingStatus.NOT_DONE.value
                model.embedding_error_code = None
                model.embedding_generation += EMBEDDING_GENERATION_INCREMENT
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = timestamp

                # 类别画像仅保存最新特征；删除旧集合后写入完整新集合。
                await self._session.execute(
                    delete(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == category_id
                    )
                )
                self._session.add_all(
                    self._feature_models(category_id, data.features, timestamp)
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category profile update failed") from error
        return self._to_profile(model, data.features)

    async def save_boundary(
        self,
        data: CategoryBoundaryData,
    ) -> CategoryBoundary:
        """按规范化类别对新增或覆盖一条最新边界。"""
        timestamp = self._now()
        try:
            async with self._session.begin():
                existing_ids = set(
                    (
                        await self._session.scalars(
                            select(ProductCategoryModel.id).where(
                                ProductCategoryModel.id.in_(
                                    (data.category_a_id, data.category_b_id)
                                )
                            )
                        )
                    ).all()
                )
                if existing_ids != {data.category_a_id, data.category_b_id}:
                    raise InvalidCategoryProfileError(
                        "Boundary categories must both exist"
                    )

                model = await self._session.scalar(
                    select(ProductCategoryBoundaryModel)
                    .where(
                        ProductCategoryBoundaryModel.category_a_id
                        == data.category_a_id,
                        ProductCategoryBoundaryModel.category_b_id
                        == data.category_b_id,
                    )
                    .with_for_update()
                )
                if model is None:
                    model = ProductCategoryBoundaryModel(
                        id=self._new_id(),
                        category_a_id=data.category_a_id,
                        category_b_id=data.category_b_id,
                        created_at=timestamp,
                        updated_at=timestamp,
                        **self._boundary_values(data),
                    )
                    self._session.add(model)
                else:
                    for key, value in self._boundary_values(data).items():
                        setattr(model, key, value)
                    model.updated_at = timestamp
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category boundary save failed") from error
        return self._to_boundary(model)

    async def get_boundary(
        self,
        category_a_id: UUID,
        category_b_id: UUID,
    ) -> CategoryBoundary | None:
        """无论传入顺序如何，都按固定 UUID 顺序读取边界。"""
        if category_a_id == category_b_id:
            raise ValueError("boundary categories must be distinct")
        if category_a_id.int > category_b_id.int:
            category_a_id, category_b_id = category_b_id, category_a_id
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryBoundaryModel).where(
                        ProductCategoryBoundaryModel.category_a_id == category_a_id,
                        ProductCategoryBoundaryModel.category_b_id == category_b_id,
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Category boundary lookup failed") from error
        return self._to_boundary(model) if model is not None else None

    async def replace_embedding_metadata(
        self,
        category_id: UUID,
        metadata: tuple[CategoryEmbeddingMetadata, ...],
        *,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> CategoryProfile:
        """原子 upsert 六类 Elasticsearch 向量元数据，并只保留最新来源文本。"""
        validated_metadata = validate_complete_embedding_metadata_set(metadata)
        timestamp = self._now()
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryModel)
                    .where(ProductCategoryModel.id == category_id)
                    .with_for_update()
                )
                if model is None:
                    raise InvalidCategoryProfileError("Category does not exist")
                self._require_embedding_claim(
                    model,
                    worker_id=worker_id,
                    generation=generation,
                )
                if model.status != CategoryStatus.DONE.value:
                    raise InvalidCategoryProfileError(
                        "Only done categories can complete vector synchronization"
                    )

                features = await self._load_features(category_id)
                profile = self._to_profile(model, features)
                expected_sources = build_category_embedding_sources(profile.data)
                for item in validated_metadata:
                    if expected_sources[item.vector_type] != item.source_text:
                        raise InvalidCategoryProfileError(
                            "Embedding metadata source text does not match category data"
                        )

                for item in validated_metadata:
                    # (category_id, vector_type) 同时是 PostgreSQL 唯一键与 Elasticsearch 文档业务键。
                    statement = insert(ProductCategoryEmbeddingModel).values(
                        id=self._new_id(),
                        category_id=category_id,
                        vector_type=item.vector_type.value,
                        source_text=item.source_text,
                        source_hash=item.source_hash,
                        model_name=item.model_name,
                        dimension=item.dimension,
                        created_at=timestamp,
                        updated_at=timestamp,
                    )
                    statement = statement.on_conflict_do_update(
                        constraint="uq_product_category_embeddings_category_type",
                        set_={
                            "source_text": item.source_text,
                            "source_hash": item.source_hash,
                            "model_name": item.model_name,
                            "dimension": item.dimension,
                            "updated_at": timestamp,
                        },
                    )
                    await self._session.execute(statement)

                model.embedding_status = CategoryEmbeddingStatus.DONE.value
                model.embedding_error_code = None
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = timestamp
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category embedding metadata replacement failed") from error
        return self._to_profile(model, features)

    async def mark_embedding_failed(
        self,
        category_id: UUID,
        *,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> None:
        """记录当前类别写入 Elasticsearch 失败，避免该类别被外部向量检索使用。"""
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryModel)
                    .where(ProductCategoryModel.id == category_id)
                    .with_for_update()
                )
                if model is None:
                    raise InvalidCategoryProfileError("Category does not exist")
                self._require_embedding_claim(
                    model,
                    worker_id=worker_id,
                    generation=generation,
                )
                model.embedding_status = CategoryEmbeddingStatus.NOT_DONE.value
                model.embedding_error_code = (
                    CATEGORY_EMBEDDING_PERMANENT_FAILURE_ERROR_CODE
                )
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = self._now()
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category embedding failure save failed") from error

    async def claim_next_embedding(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> CategoryEmbeddingWorkItem | None:
        """隔离不符合领域契约的记录，再跳锁领取最早的无错误未完成类别。"""
        normalized_worker_id = self._validate_lease(worker_id, lease_until)
        claim_time = self._now()
        claimed_profile: CategoryProfile | None = None
        try:
            async with self._session.begin():
                while claimed_profile is None:
                    model = await self._session.scalar(
                        select(ProductCategoryModel)
                        .where(
                            ProductCategoryModel.embedding_status
                            == CategoryEmbeddingStatus.NOT_DONE.value,
                            ProductCategoryModel.embedding_error_code.is_(None),
                            or_(
                                ProductCategoryModel.embedding_lease_until.is_(None),
                                ProductCategoryModel.embedding_lease_until < claim_time,
                            ),
                        )
                        .order_by(
                            ProductCategoryModel.updated_at,
                            ProductCategoryModel.id,
                        )
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )
                    if model is None:
                        return None
                    try:
                        features = await self._load_features(model.id)
                        claimed_profile = self._to_profile(model, features)
                    except (ValidationError, ValueError):
                        # 旧版本或人工 SQL 可能留下违反当前 DONE 完整性契约的记录。
                        # 两值状态无法单独表达失败，因此错误码负责永久隔离；正式
                        # update 补齐数据时会递增 generation 并清空错误码后重新领取。
                        model.embedding_status = CategoryEmbeddingStatus.NOT_DONE.value
                        model.embedding_error_code = (
                            CATEGORY_EMBEDDING_PERMANENT_FAILURE_ERROR_CODE
                        )
                        model.embedding_lease_owner = None
                        model.embedding_lease_until = None
                        model.updated_at = claim_time
                        await self._session.flush()
                        continue
                    model.embedding_lease_owner = normalized_worker_id
                    model.embedding_lease_until = lease_until
                    await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category embedding claim failed") from error
        return CategoryEmbeddingWorkItem(category=claimed_profile)

    async def renew_embedding_lease(
        self,
        category_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool:
        normalized_worker_id = self._validate_lease(worker_id, lease_until)
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductCategoryModel)
                    .where(
                        ProductCategoryModel.id == category_id,
                        ProductCategoryModel.embedding_status
                        == CategoryEmbeddingStatus.NOT_DONE.value,
                        ProductCategoryModel.embedding_error_code.is_(None),
                        ProductCategoryModel.embedding_generation == generation,
                        ProductCategoryModel.embedding_lease_owner
                        == normalized_worker_id,
                    )
                    .values(embedding_lease_until=lease_until)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Category embedding lease renewal failed") from error
        return result.rowcount == 1

    async def release_embedding_lease(
        self,
        category_id: UUID,
        worker_id: str,
        generation: int,
    ) -> bool:
        normalized_worker_id = self._validate_worker_id(worker_id)
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductCategoryModel)
                    .where(
                        ProductCategoryModel.id == category_id,
                        ProductCategoryModel.embedding_status
                        == CategoryEmbeddingStatus.NOT_DONE.value,
                        ProductCategoryModel.embedding_error_code.is_(None),
                        ProductCategoryModel.embedding_generation == generation,
                        ProductCategoryModel.embedding_lease_owner
                        == normalized_worker_id,
                    )
                    .values(
                        embedding_lease_owner=None,
                        embedding_lease_until=None,
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Category embedding lease release failed") from error
        return result.rowcount == 1

    async def mark_embedding_not_applicable(
        self,
        category_id: UUID,
        *,
        worker_id: str,
        generation: int,
    ) -> CategoryProfile:
        """完成 NOT_DONE 类别的 ES 去激活，并清除已失效的六类元数据。"""
        timestamp = self._now()
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryModel)
                    .where(ProductCategoryModel.id == category_id)
                    .with_for_update()
                )
                if model is None:
                    raise InvalidCategoryProfileError("Category does not exist")
                self._require_embedding_claim(
                    model,
                    worker_id=worker_id,
                    generation=generation,
                )
                if model.status == CategoryStatus.DONE.value:
                    raise InvalidCategoryProfileError(
                        "Done category cannot be marked as not applicable"
                    )
                await self._session.execute(
                    delete(ProductCategoryEmbeddingModel).where(
                        ProductCategoryEmbeddingModel.category_id == category_id
                    )
                )
                model.embedding_status = CategoryEmbeddingStatus.DONE.value
                model.embedding_error_code = None
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = timestamp
                features = await self._load_features(category_id)
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError(
                "Category embedding deactivation save failed"
            ) from error
        return self._to_profile(model, features)

    def _validate_lease(self, worker_id: str, lease_until: datetime) -> str:
        normalized_worker_id = self._validate_worker_id(worker_id)
        if lease_until.tzinfo is None or lease_until <= self._now():
            raise ValueError("embedding lease deadline must be a future aware datetime")
        return normalized_worker_id

    @staticmethod
    def _validate_worker_id(worker_id: str) -> str:
        normalized = worker_id.strip()
        if not normalized or len(normalized) > EMBEDDING_LEASE_OWNER_MAX_LENGTH:
            raise ValueError("embedding worker id is invalid")
        return normalized

    @classmethod
    def _require_embedding_claim(
        cls,
        model: ProductCategoryModel,
        *,
        worker_id: str | None,
        generation: int | None,
    ) -> None:
        if worker_id is None and generation is None:
            return
        if worker_id is None or generation is None:
            raise InvalidCategoryProfileError(
                "Embedding writeback requires worker and generation together"
            )
        if (
            model.embedding_status != CategoryEmbeddingStatus.NOT_DONE.value
            or model.embedding_error_code is not None
            or model.embedding_generation != generation
            or model.embedding_lease_owner != cls._validate_worker_id(worker_id)
        ):
            raise InvalidCategoryProfileError("Embedding claim is stale or lost")

    async def _get_one(self, condition: object) -> CategoryProfile | None:
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductCategoryModel).where(condition)
                )
                if model is None:
                    return None
                features = await self._load_features(model.id)
        except SQLAlchemyError as error:
            raise PersistenceError("Category profile lookup failed") from error
        return self._to_profile(model, features)

    async def _validate_parent(
        self,
        data: CategoryProfileData,
        *,
        category_id: UUID,
    ) -> None:
        """验证父类别存在且层级恰好相差一级。"""
        if data.parent_id is None:
            return
        if data.parent_id == category_id:
            raise InvalidCategoryProfileError("Category cannot be its own parent")
        parent = await self._session.scalar(
            select(ProductCategoryModel).where(
                ProductCategoryModel.id == data.parent_id
            )
        )
        if parent is None:
            raise InvalidCategoryProfileError("Category parent does not exist")
        if parent.category_level + CATEGORY_LEVEL_INCREMENT != data.category_level:
            raise InvalidCategoryProfileError(
                "Category level must be exactly one greater than its parent"
            )

    async def _load_features(
        self,
        category_id: UUID,
    ) -> tuple[CategoryFeature, ...]:
        """读取最新特征；向量文本在领域层按规范化文本再次确定性排序。"""
        models = (
            await self._session.scalars(
                select(ProductCategoryFeatureModel)
                .where(ProductCategoryFeatureModel.category_id == category_id)
                .order_by(
                    ProductCategoryFeatureModel.feature_type,
                    ProductCategoryFeatureModel.feature_text,
                )
            )
        ).all()
        return tuple(
            CategoryFeature(
                feature_type=CategoryFeatureType(model.feature_type),
                feature_text=model.feature_text,
                description=model.description,
            )
            for model in models
        )

    def _feature_models(
        self,
        category_id: UUID,
        features: tuple[CategoryFeature, ...],
        timestamp: datetime,
    ) -> list[ProductCategoryFeatureModel]:
        """将已完成领域校验的最新语义特征转换为 ORM 实体。"""
        return [
            ProductCategoryFeatureModel(
                id=self._new_id(),
                category_id=category_id,
                feature_type=feature.feature_type.value,
                feature_text=feature.feature_text,
                description=feature.description,
                created_at=timestamp,
                updated_at=timestamp,
            )
            for feature in features
        ]

    @staticmethod
    def _category_values(data: CategoryProfileData) -> dict[str, object]:
        """构造类别主体列，不包含删除的编码、别名、来源和版本字段。"""
        return {
            "name": data.name,
            "parent_id": data.parent_id,
            "category_level": data.category_level,
            "definition": data.definition,
            "keywords": list(data.keywords),
            "search_boost_terms": list(data.search_boost_terms),
            "status": data.status.value,
        }

    @staticmethod
    def _boundary_values(data: CategoryBoundaryData) -> dict[str, object]:
        """构造边界列，不包含已删除的相似原因和双向决策规则。"""
        return {
            "key_difference": data.key_difference,
            "shared_features": list(data.shared_features),
            "category_a_features": list(data.category_a_features),
            "category_b_features": list(data.category_b_features),
            "status": data.status.value,
        }

    @staticmethod
    def _to_profile(
        model: ProductCategoryModel,
        features: tuple[CategoryFeature, ...],
    ) -> CategoryProfile:
        """将数据库当前记录转换为不可变领域快照。"""
        return CategoryProfile(
            id=model.id,
            name=model.name,
            parent_id=model.parent_id,
            category_level=model.category_level,
            definition=model.definition,
            keywords=tuple(model.keywords),
            search_boost_terms=tuple(model.search_boost_terms),
            status=CategoryStatus(model.status),
            features=features,
            embedding_status=CategoryEmbeddingStatus(model.embedding_status),
            embedding_error_code=model.embedding_error_code,
            embedding_generation=model.embedding_generation,
            created_at=model.created_at,
            updated_at=model.updated_at,
        )

    @staticmethod
    def _to_boundary(model: ProductCategoryBoundaryModel) -> CategoryBoundary:
        """将数据库边界记录转换为固定方向的领域快照。"""
        return CategoryBoundary(
            id=model.id,
            category_a_id=model.category_a_id,
            category_b_id=model.category_b_id,
            key_difference=model.key_difference,
            shared_features=tuple(model.shared_features),
            category_a_features=tuple(model.category_a_features),
            category_b_features=tuple(model.category_b_features),
            status=BoundaryStatus(model.status),
            created_at=model.created_at,
            updated_at=model.updated_at,
        )
