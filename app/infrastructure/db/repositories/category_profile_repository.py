from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, or_, select, update as sql_update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import ValidationError

from app.domain.category_profile import (
    BoundaryStatus,
    CategoryBoundary,
    CategoryBoundaryData,
    CategoryEmbeddingMetadata,
    CategoryEmbeddingSource,
    CategoryEmbeddingStatus,
    CategorySemantic,
    CategorySemanticAspect,
    CategoryProfile,
    CategoryProfileData,
    CategoryStatus,
    CategoryVectorType,
    REQUIRED_DONE_SEMANTIC_FEATURE_TYPES,
    build_category_composite_profile,
    normalize_category_text,
    validate_complete_embedding_source_set,
    validate_complete_embedding_metadata_set,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryBoundaryModel,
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
from app.infrastructure.db.repositories.product_category_classification_repository import (
    invalidate_all_product_category_analyses_locked,
    invalidate_boundary_pair_analyses_locked,
)
from app.infrastructure.db.repositories.bid_device_category_classification_repository import (
    invalidate_all_bid_device_category_analyses_locked,
)


CATEGORY_LEVEL_INCREMENT = 1
CATEGORY_EMBEDDING_PERMANENT_FAILURE_ERROR_CODE = "CATEGORY_EMBEDDING_PERMANENT_FAILURE"


class SqlAlchemyCategoryProfileRepository:
    """以短事务保存人工类别、特征内容和同一行内的向量生成元数据。"""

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
                # 主表必须先 flush，后续五类语义及派生画像写入才能满足外键约束。
                await self._session.flush()
                self._session.add_all(
                    self._feature_models(category_id, data, timestamp)
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category profile creation failed") from error
        return self._to_profile(model, data.semantics)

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
                current_semantics = await self._load_semantics(category_id)
                current_profile = self._to_profile(model, current_semantics)
                if current_profile.data == data:
                    return current_profile
                for key, value in self._category_values(data).items():
                    setattr(model, key, value)
                model.embedding_status = CategoryEmbeddingStatus.NOT_DONE.value
                model.embedding_error_code = None
                model.embedding_generation += EMBEDDING_GENERATION_INCREMENT
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = timestamp

                # 五类人工语义和派生综合画像必须整体替换，避免冗余内容发生漂移。
                await self._session.execute(
                    delete(ProductCategoryFeatureModel).where(
                        ProductCategoryFeatureModel.category_id == category_id
                    )
                )
                self._session.add_all(
                    self._feature_models(category_id, data, timestamp)
                )
                await self._session.flush()
                await invalidate_all_product_category_analyses_locked(
                    self._session,
                    timestamp,
                )
                await invalidate_all_bid_device_category_analyses_locked(
                    self._session,
                    timestamp,
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Category profile update failed") from error
        return self._to_profile(model, data.semantics)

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
                    boundary_changed = True
                else:
                    requested_values = self._boundary_values(data)
                    boundary_changed = any(
                        getattr(model, key) != value
                        for key, value in requested_values.items()
                    )
                    if not boundary_changed:
                        return self._to_boundary(model)
                    for key, value in requested_values.items():
                        setattr(model, key, value)
                    model.updated_at = timestamp
                await self._session.flush()
                if boundary_changed:
                    await invalidate_boundary_pair_analyses_locked(
                        self._session,
                        data.category_a_id,
                        data.category_b_id,
                        timestamp,
                    )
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
        """原子校验并更新六条特征行的 Elasticsearch 向量生成元数据。"""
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

                feature_models = (
                    await self._session.scalars(
                        select(ProductCategoryFeatureModel)
                        .where(
                            ProductCategoryFeatureModel.category_id == category_id,
                            ProductCategoryFeatureModel.aspect.in_(
                                tuple(item.value for item in CategoryVectorType)
                            ),
                        )
                        .with_for_update()
                    )
                ).all()
                try:
                    expected_sources = self._embedding_sources_from_models(
                        feature_models
                    )
                except (ValidationError, ValueError) as error:
                    raise InvalidCategoryProfileError(
                        "Category embedding features are incomplete or invalid"
                    ) from error

                metadata_by_type = {
                    item.vector_type: item for item in validated_metadata
                }
                models_by_type = {
                    CategoryVectorType(item.aspect): item
                    for item in feature_models
                }
                for source in expected_sources:
                    item = metadata_by_type[source.vector_type]
                    if source.content != item.source_text:
                        raise InvalidCategoryProfileError(
                            "Embedding metadata source text does not match category feature"
                        )
                    feature_model = models_by_type[source.vector_type]
                    feature_model.embedding_source_hash = item.source_hash
                    feature_model.embedding_model_name = item.model_name
                    feature_model.embedding_dimension = item.dimension
                    feature_model.updated_at = timestamp

                model.embedding_status = CategoryEmbeddingStatus.DONE.value
                model.embedding_error_code = None
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = timestamp
                semantics = await self._load_semantics(category_id)
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Category embedding metadata replacement failed") from error
        return self._to_profile(model, semantics)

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
                timestamp = self._now()
                model.updated_at = timestamp
                # 永久失败时不能保留一组可能对应旧 generation 的 READY 元数据。
                await self._session.execute(
                    sql_update(ProductCategoryFeatureModel)
                    .where(ProductCategoryFeatureModel.category_id == category_id)
                    .values(
                        embedding_source_hash=None,
                        embedding_model_name=None,
                        embedding_dimension=None,
                        updated_at=timestamp,
                    )
                )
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
        claimed_sources: tuple[CategoryEmbeddingSource, ...] = ()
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
                        semantics = await self._load_semantics(model.id)
                        candidate_profile = self._to_profile(model, semantics)
                        candidate_sources = (
                            await self._load_embedding_sources(model.id)
                            if candidate_profile.status is CategoryStatus.DONE
                            else ()
                        )
                        # 只有类别和六条来源都通过校验后才结束扫描循环。
                        claimed_profile = candidate_profile
                        claimed_sources = candidate_sources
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
        return CategoryEmbeddingWorkItem(
            category=claimed_profile,
            sources=claimed_sources,
        )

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
        """完成 NOT_DONE 类别的 ES 去激活，并清空特征行的生成元数据。"""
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
                    sql_update(ProductCategoryFeatureModel)
                    .where(ProductCategoryFeatureModel.category_id == category_id)
                    .values(
                        embedding_source_hash=None,
                        embedding_model_name=None,
                        embedding_dimension=None,
                        updated_at=timestamp,
                    )
                )
                model.embedding_status = CategoryEmbeddingStatus.DONE.value
                model.embedding_error_code = None
                model.embedding_lease_owner = None
                model.embedding_lease_until = None
                model.updated_at = timestamp
                semantics = await self._load_semantics(category_id)
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError(
                "Category embedding deactivation save failed"
            ) from error
        return self._to_profile(model, semantics)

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
                semantics = await self._load_semantics(model.id)
        except SQLAlchemyError as error:
            raise PersistenceError("Category profile lookup failed") from error
        return self._to_profile(model, semantics)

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

    async def _load_semantics(
        self,
        category_id: UUID,
    ) -> tuple[CategorySemantic, ...]:
        """按与 Product 一致的固定方面顺序读取类别的五条语义。"""
        models = (
            await self._session.scalars(
                select(ProductCategoryFeatureModel)
                .where(
                    ProductCategoryFeatureModel.category_id == category_id,
                    ProductCategoryFeatureModel.aspect.in_(
                        tuple(item.value for item in CategorySemanticAspect)
                    ),
                )
                .order_by(
                    ProductCategoryFeatureModel.aspect,
                )
            )
        ).all()
        return tuple(
            CategorySemantic(
                aspect=CategorySemanticAspect(model.aspect),
                content=model.content,
            )
            for model in models
        )

    async def _load_embedding_sources(
        self,
        category_id: UUID,
    ) -> tuple[CategoryEmbeddingSource, ...]:
        """直接读取类别的六条特征 content，并拒绝任何缺失或重复集合。"""
        models = (
            await self._session.scalars(
                select(ProductCategoryFeatureModel).where(
                    ProductCategoryFeatureModel.category_id == category_id,
                    ProductCategoryFeatureModel.aspect.in_(
                        tuple(item.value for item in CategoryVectorType)
                    ),
                )
            )
        ).all()
        return self._embedding_sources_from_models(models)

    @staticmethod
    def _embedding_sources_from_models(
        models: list[ProductCategoryFeatureModel],
    ) -> tuple[CategoryEmbeddingSource, ...]:
        """把 ORM 行转换为领域来源，并统一完成六类集合校验和排序。"""
        sources = tuple(
            CategoryEmbeddingSource(
                vector_type=CategoryVectorType(model.aspect),
                content=model.content,
            )
            for model in models
        )
        return validate_complete_embedding_source_set(sources)

    def _feature_models(
        self,
        category_id: UUID,
        data: CategoryProfileData,
        timestamp: datetime,
    ) -> list[ProductCategoryFeatureModel]:
        """持久化人工语义；事实完整时同时生成一条不可独立提交的综合画像。"""
        models = [
            ProductCategoryFeatureModel(
                id=self._new_id(),
                category_id=category_id,
                aspect=semantic.aspect.value,
                content=semantic.content,
                embedding_source_hash=None,
                embedding_model_name=None,
                embedding_dimension=None,
                created_at=timestamp,
                updated_at=timestamp,
            )
            for semantic in data.semantics
        ]
        present_aspects = {semantic.aspect for semantic in data.semantics}
        if (
            data.definition
            and present_aspects == REQUIRED_DONE_SEMANTIC_FEATURE_TYPES
        ):
            models.append(
                ProductCategoryFeatureModel(
                    id=self._new_id(),
                    category_id=category_id,
                    aspect=CategoryVectorType.综合画像.value,
                    content=build_category_composite_profile(data),
                    embedding_source_hash=None,
                    embedding_model_name=None,
                    embedding_dimension=None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )
        return models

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
        """构造只包含双方特征和状态的边界持久化字段。"""
        return {
            "category_a_features": list(data.category_a_features),
            "category_b_features": list(data.category_b_features),
            "status": data.status.value,
        }

    @staticmethod
    def _to_profile(
        model: ProductCategoryModel,
        semantics: tuple[CategorySemantic, ...],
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
            semantics=semantics,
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
            category_a_features=tuple(model.category_a_features),
            category_b_features=tuple(model.category_b_features),
            status=BoundaryStatus(model.status),
            created_at=model.created_at,
            updated_at=model.updated_at,
        )
