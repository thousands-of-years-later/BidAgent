from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import delete, or_, select, update as sql_update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.product import (
    PRODUCT_ERROR_CODE_MAX_LENGTH,
    SHA256_HEX_PATTERN,
    Product,
    ProductData,
    ProductEmbeddingStatus,
    ProductKnowledgeData,
    ProductSemanticText,
    ProductSemanticTextData,
    ProductSourceReference,
    ProductSpecification,
    ProductSpecificationData,
    build_product_semantic_es_document_id,
)
from app.domain.vector_index import ProductEmbeddingWorkItem
# ProductModel 使用复合外键引用类别表；仓储被独立加载时也必须先把目标表注册到同一 MetaData。
from app.infrastructure.db.models.category_profile import ProductCategoryModel  # noqa: F401
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product import (
    ProductModel,
    ProductSemanticTextModel,
    ProductSpecificationModel,
)
from app.infrastructure.db.repositories.bid_device_product_compliance_repository import (
    mark_product_compliance_stale_for_categories_locked,
)
from app.domain.product_profile import ProductProfileStatus
from app.infrastructure.db.models.product_profile import (
    ProductProfileEmbeddingModel,
    ProductProfileFeatureModel,
    ProductProfileModel,
)
from app.infrastructure.db.repositories.product_category_classification_repository import (
    ensure_product_category_analysis_locked,
    invalidate_product_category_analysis_locked,
)
from app.shared.exceptions import (
    InvalidProductError,
    PersistenceError,
    ProductPersistenceConflictError,
)
from app.shared.constants import (
    EMBEDDING_GENERATION_INCREMENT,
    EMBEDDING_LEASE_OWNER_MAX_LENGTH,
    INITIAL_EMBEDDING_GENERATION,
    MAX_EMBEDDING_BATCH_SIZE,
)


class SqlAlchemyProductRepository:
    """以原始文档版本为边界原子保存产品、统一语义文本和 KV 参数。"""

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

    async def create_products_from_document(
        self,
        products: tuple[ProductData, ...],
    ) -> tuple[Product, ...]:
        """幂等创建同一文档版本识别出的全部产品，冲突时整体回滚。"""
        self._validate_product_batch(products)
        timestamp = self._now()
        persisted: list[ProductModel] = []
        try:
            async with self._session.begin():
                document_id = products[0].document_id
                document_exists = await self._session.scalar(
                    select(OriDocumentModel.id)
                    .where(OriDocumentModel.id == document_id)
                    .with_for_update()
                )
                if document_exists is None:
                    raise InvalidProductError("Product source document does not exist")

                for data in products:
                    statement = insert(ProductModel).values(
                        id=self._new_id(),
                        # 当前流程只抽取产品事实，不推断所属类别。
                        category_id=None,
                        category_level=None,
                        document_id=data.document_id,
                        name=data.name,
                        model=data.model,
                        source_object_key=data.source_object_key,
                        source_hash=data.source_hash,
                        status=data.status.value,
                        embedding_status=ProductEmbeddingStatus.NOT_DONE.value,
                        created_at=timestamp,
                        updated_at=timestamp,
                    )
                    # 两个部分唯一索引共同覆盖有型号和无型号产品；无目标 DO NOTHING
                    # 能在并发重放时复用已提交记录，再由下方逐字段核对是否完全幂等。
                    await self._session.execute(statement.on_conflict_do_nothing())
                    model = await self._find_locked_identity(data)
                    if model is None:
                        raise PersistenceError("Product insert did not produce a row")
                    self._require_idempotent_match(model, data)
                    await ensure_product_category_analysis_locked(
                        self._session,
                        model.id,
                        timestamp,
                        new_id=self._new_id,
                    )
                    persisted.append(model)
        except SQLAlchemyError as error:
            raise PersistenceError("Product batch persistence failed") from error
        return tuple(self._to_product(model) for model in persisted)

    async def get_by_id(self, product_id: UUID) -> Product | None:
        """按产品内部 ID 读取当前文档版本下的产品快照。"""
        try:
            async with self._session.begin():
                model = await self._session.scalar(
                    select(ProductModel).where(ProductModel.id == product_id)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product lookup failed") from error
        return self._to_product(model) if model is not None else None

    async def list_by_document(self, document_id: UUID) -> tuple[Product, ...]:
        """按稳定名称、型号和 ID 返回一个原始文档版本识别出的全部产品。"""
        try:
            async with self._session.begin():
                models = (
                    await self._session.scalars(
                        select(ProductModel)
                        .where(ProductModel.document_id == document_id)
                        .order_by(ProductModel.name, ProductModel.model, ProductModel.id)
                    )
                ).all()
        except SQLAlchemyError as error:
            raise PersistenceError("Document product lookup failed") from error
        return tuple(self._to_product(model) for model in models)

    async def replace_document_knowledge(
        self,
        document_id: UUID,
        knowledge: tuple[ProductKnowledgeData, ...],
    ) -> tuple[ProductKnowledgeData, ...]:
        """锁定同一文档全部产品，并在一个事务中替换语义块与 KV 参数。"""
        if not knowledge:
            raise InvalidProductError("Document product knowledge must not be empty")
        requested_ids = tuple(item.product_id for item in knowledge)
        if len(set(requested_ids)) != len(requested_ids):
            raise InvalidProductError("Document product knowledge contains duplicate products")
        timestamp = self._now()
        try:
            async with self._session.begin():
                products = (
                    await self._session.scalars(
                        select(ProductModel)
                        .where(ProductModel.document_id == document_id)
                        .order_by(ProductModel.id)
                        .with_for_update()
                    )
                ).all()
                products_by_id = {product.id: product for product in products}
                if set(products_by_id) != set(requested_ids):
                    raise InvalidProductError(
                        "Knowledge products must match persisted document products exactly"
                    )
                knowledge_by_id = {item.product_id: item for item in knowledge}
                previous_category_ids = {
                    product.category_id
                    for product in products
                    if product.category_id is not None
                }
                for product in products:
                    data = knowledge_by_id[product.id]
                    await self._replace_semantic_texts_locked(
                        product,
                        data.semantic_texts,
                        timestamp,
                    )
                    await self._replace_specifications_locked(
                        product,
                        data.specifications,
                        timestamp,
                    )
                await mark_product_compliance_stale_for_categories_locked(
                    self._session,
                    previous_category_ids,
                    timestamp,
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Document product knowledge replacement failed") from error
        return knowledge

    async def replace_semantic_texts(
        self,
        product_id: UUID,
        semantic_texts: tuple[ProductSemanticTextData, ...],
    ) -> tuple[ProductSemanticText, ...]:
        """按产品内连续序号原子写入或覆盖同一组产品语义块。"""
        ordered = self._validate_semantic_batch(semantic_texts)
        timestamp = self._now()
        try:
            async with self._session.begin():
                product = await self._get_locked_product(product_id)
                previous_category_id = product.category_id
                persisted = await self._replace_semantic_texts_locked(
                    product,
                    ordered,
                    timestamp,
                )
                await mark_product_compliance_stale_for_categories_locked(
                    self._session,
                    {previous_category_id} if previous_category_id is not None else set(),
                    timestamp,
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product semantic text replacement failed") from error
        return tuple(self._to_semantic_text(model) for model in persisted)

    async def get_semantic_texts(
        self,
        product_id: UUID,
    ) -> tuple[ProductSemanticText, ...]:
        """按产品内一基连续序号返回产品语义块。"""
        try:
            async with self._session.begin():
                models = (
                    await self._session.scalars(
                        select(ProductSemanticTextModel)
                        .where(ProductSemanticTextModel.product_id == product_id)
                        .order_by(ProductSemanticTextModel.sequence_no)
                    )
                ).all()
        except SQLAlchemyError as error:
            raise PersistenceError("Product semantic text lookup failed") from error
        return tuple(self._to_semantic_text(model) for model in models)

    async def replace_specifications(
        self,
        product_id: UUID,
        specifications: tuple[ProductSpecificationData, ...],
    ) -> tuple[ProductSpecification, ...]:
        """整体替换产品 KV 参数；同名冲突值按输入多行原样保留。"""
        timestamp = self._now()
        persisted: list[ProductSpecificationModel] = []
        try:
            async with self._session.begin():
                product = await self._get_locked_product(product_id)
                persisted = await self._replace_specifications_locked(
                    product,
                    specifications,
                    timestamp,
                )
                await mark_product_compliance_stale_for_categories_locked(
                    self._session,
                    {product.category_id} if product.category_id is not None else set(),
                    timestamp,
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product specification replacement failed") from error
        return tuple(self._to_specification(model) for model in persisted)

    async def get_specifications(
        self,
        product_id: UUID,
    ) -> tuple[ProductSpecification, ...]:
        """返回产品全部 KV 参数；不按名称去重，以保留冲突值。"""
        try:
            async with self._session.begin():
                models = (
                    await self._session.scalars(
                        select(ProductSpecificationModel)
                        .where(ProductSpecificationModel.product_id == product_id)
                        .order_by(
                            ProductSpecificationModel.spec_name,
                            ProductSpecificationModel.created_at,
                            ProductSpecificationModel.id,
                        )
                    )
                ).all()
        except SQLAlchemyError as error:
            raise PersistenceError("Product specification lookup failed") from error
        return tuple(self._to_specification(model) for model in models)

    async def mark_embedding_ready(
        self,
        product_id: UUID,
        *,
        sequence_no: int,
        source_hash: str,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> Product:
        """核对语义输入摘要后记录单块 ES 成功，并更新产品聚合状态。"""
        normalized_hash = self._validate_embedding_writeback(
            sequence_no=sequence_no,
            source_hash=source_hash,
        )
        timestamp = self._now()
        try:
            async with self._session.begin():
                product = await self._get_locked_product(product_id)
                semantic = await self._get_locked_semantic(product_id, sequence_no)
                self._require_embedding_claim(
                    semantic,
                    worker_id=worker_id,
                    generation=generation,
                )
                if semantic.source_hash != normalized_hash:
                    raise ProductPersistenceConflictError(
                        "Embedding source hash does not match current semantic text"
                    )
                if semantic.embedding_status != ProductEmbeddingStatus.DONE.value:
                    semantic.embedding_status = ProductEmbeddingStatus.DONE.value
                    semantic.error_code = None
                    semantic.embedded_at = timestamp
                    semantic.updated_at = timestamp
                semantic.embedding_lease_owner = None
                semantic.embedding_lease_until = None
                await self._session.flush()
                statuses = tuple(
                    await self._session.scalars(
                        select(ProductSemanticTextModel.embedding_status).where(
                            ProductSemanticTextModel.product_id == product_id
                        )
                    )
                )
                product.embedding_status = self._aggregate_embedding_status(statuses).value
                product.updated_at = timestamp
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product embedding success save failed") from error
        return self._to_product(product)

    async def mark_embedding_failed(
        self,
        product_id: UUID,
        *,
        sequence_no: int,
        error_code: str,
        worker_id: str | None = None,
        generation: int | None = None,
    ) -> Product:
        """只保存受限错误类型并将语义块及产品聚合状态标记为失败。"""
        normalized_code = error_code.strip()
        if not normalized_code or len(normalized_code) > PRODUCT_ERROR_CODE_MAX_LENGTH:
            raise InvalidProductError("Embedding error code is invalid")
        if sequence_no < 1:
            raise InvalidProductError("Semantic document sequence must be positive")
        timestamp = self._now()
        try:
            async with self._session.begin():
                product = await self._get_locked_product(product_id)
                semantic = await self._get_locked_semantic(product_id, sequence_no)
                self._require_embedding_claim(
                    semantic,
                    worker_id=worker_id,
                    generation=generation,
                )
                semantic.embedding_status = ProductEmbeddingStatus.NOT_DONE.value
                semantic.embedding_lease_owner = None
                semantic.embedding_lease_until = None
                semantic.error_code = normalized_code
                semantic.embedded_at = None
                semantic.updated_at = timestamp
                product.embedding_status = ProductEmbeddingStatus.NOT_DONE.value
                product.updated_at = timestamp
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product embedding failure save failed") from error
        return self._to_product(product)

    async def claim_embedding_batch(
        self,
        worker_id: str,
        lease_until: datetime,
        *,
        limit: int,
    ) -> tuple[ProductEmbeddingWorkItem, ...]:
        """跳锁领取最多一个远程 Embedding 批次的语义块。"""
        normalized_worker_id = self._validate_lease(worker_id, lease_until)
        if not 1 <= limit <= MAX_EMBEDDING_BATCH_SIZE:
            raise ValueError("embedding claim limit is invalid")
        claim_time = self._now()
        try:
            async with self._session.begin():
                semantics = list(
                    (
                        await self._session.scalars(
                            select(ProductSemanticTextModel)
                            .where(
                                ProductSemanticTextModel.embedding_status
                                == ProductEmbeddingStatus.NOT_DONE.value,
                                ProductSemanticTextModel.error_code.is_(None),
                                or_(
                                    ProductSemanticTextModel.embedding_lease_until.is_(
                                        None
                                    ),
                                    ProductSemanticTextModel.embedding_lease_until
                                    < claim_time,
                                ),
                            )
                            .order_by(
                                ProductSemanticTextModel.updated_at,
                                ProductSemanticTextModel.id,
                            )
                            .with_for_update(skip_locked=True)
                            .limit(limit)
                        )
                    ).all()
                )
                if not semantics:
                    return ()
                for semantic in semantics:
                    semantic.embedding_lease_owner = normalized_worker_id
                    semantic.embedding_lease_until = lease_until
                product_ids = {semantic.product_id for semantic in semantics}
                products = list(
                    (
                        await self._session.scalars(
                            select(ProductModel).where(ProductModel.id.in_(product_ids))
                        )
                    ).all()
                )
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product embedding batch claim failed") from error
        products_by_id = {product.id: product for product in products}
        if set(products_by_id) != product_ids:
            raise PersistenceError("Claimed semantic text has no product")
        return tuple(
            ProductEmbeddingWorkItem(
                product=self._to_product(products_by_id[semantic.product_id]),
                semantic_text=self._to_semantic_text(semantic),
            )
            for semantic in semantics
        )

    async def renew_embedding_leases(
        self,
        semantic_text_ids: tuple[UUID, ...],
        worker_id: str,
        lease_until: datetime,
    ) -> int:
        normalized_worker_id = self._validate_lease(worker_id, lease_until)
        if not semantic_text_ids:
            return 0
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductSemanticTextModel)
                    .where(
                        ProductSemanticTextModel.id.in_(semantic_text_ids),
                        ProductSemanticTextModel.embedding_status
                        == ProductEmbeddingStatus.NOT_DONE.value,
                        ProductSemanticTextModel.error_code.is_(None),
                        ProductSemanticTextModel.embedding_lease_owner
                        == normalized_worker_id,
                    )
                    .values(embedding_lease_until=lease_until)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product embedding lease renewal failed") from error
        return result.rowcount

    async def release_embedding_leases(
        self,
        semantic_text_ids: tuple[UUID, ...],
        worker_id: str,
    ) -> int:
        normalized_worker_id = self._validate_worker_id(worker_id)
        if not semantic_text_ids:
            return 0
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductSemanticTextModel)
                    .where(
                        ProductSemanticTextModel.id.in_(semantic_text_ids),
                        ProductSemanticTextModel.embedding_status
                        == ProductEmbeddingStatus.NOT_DONE.value,
                        ProductSemanticTextModel.error_code.is_(None),
                        ProductSemanticTextModel.embedding_lease_owner
                        == normalized_worker_id,
                    )
                    .values(
                        embedding_lease_owner=None,
                        embedding_lease_until=None,
                    )
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product embedding lease release failed") from error
        return result.rowcount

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
        semantic: ProductSemanticTextModel,
        *,
        worker_id: str | None,
        generation: int | None,
    ) -> None:
        if worker_id is None and generation is None:
            return
        if worker_id is None or generation is None:
            raise ProductPersistenceConflictError(
                "Embedding writeback requires worker and generation together"
            )
        if (
            semantic.embedding_status != ProductEmbeddingStatus.NOT_DONE.value
            or semantic.error_code is not None
            or semantic.embedding_generation != generation
            or semantic.embedding_lease_owner != cls._validate_worker_id(worker_id)
        ):
            raise ProductPersistenceConflictError("Embedding claim is stale or lost")

    async def _replace_semantic_texts_locked(
        self,
        product: ProductModel,
        semantic_texts: tuple[ProductSemanticTextData, ...],
        timestamp: datetime,
    ) -> list[ProductSemanticTextModel]:
        """调用方持有产品锁和事务时，幂等覆盖固定序号集合。"""
        ordered = self._validate_semantic_batch(semantic_texts)
        existing = (
            await self._session.scalars(
                select(ProductSemanticTextModel)
                .where(ProductSemanticTextModel.product_id == product.id)
                .with_for_update()
            )
        ).all()
        by_sequence = {item.sequence_no: item for item in existing}
        existing_sequences = set(by_sequence)
        requested_sequences = {item.sequence_no for item in ordered}
        if existing_sequences and existing_sequences != requested_sequences:
            # 当前表没有 ES 删除 outbox；序号集合一旦生成便不可改变，否则旧的
            # 确定性 ES 文档 ID 可能成为仍可召回的孤儿数据。
            raise ProductPersistenceConflictError(
                "Semantic document sequence set is immutable after creation"
            )

        changed = not existing_sequences
        persisted: list[ProductSemanticTextModel] = []
        for data in ordered:
            source_refs = self._source_references_json(data.source_refs)
            model = by_sequence.get(data.sequence_no)
            if model is None:
                model = ProductSemanticTextModel(
                    id=self._new_id(),
                    product_id=product.id,
                    semantic_text=data.semantic_text,
                    source_hash=data.source_hash,
                    source_refs=source_refs,
                    sequence_no=data.sequence_no,
                    embedding_model=data.embedding_model,
                    embedding_dimension=data.embedding_dimension,
                    es_document_id=build_product_semantic_es_document_id(
                        product.id,
                        data.sequence_no,
                    ),
                    embedding_status=ProductEmbeddingStatus.NOT_DONE.value,
                    embedding_generation=INITIAL_EMBEDDING_GENERATION,
                    embedding_lease_owner=None,
                    embedding_lease_until=None,
                    error_code=None,
                    embedded_at=None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                self._session.add(model)
            else:
                vector_input_changed = (
                    model.semantic_text != data.semantic_text
                    or model.source_hash != data.source_hash
                    or model.embedding_model != data.embedding_model
                    or model.embedding_dimension != data.embedding_dimension
                )
                evidence_changed = model.source_refs != source_refs
                if vector_input_changed or evidence_changed:
                    model.semantic_text = data.semantic_text
                    model.source_hash = data.source_hash
                    model.source_refs = source_refs
                    model.embedding_model = data.embedding_model
                    model.embedding_dimension = data.embedding_dimension
                    model.updated_at = timestamp
                if vector_input_changed or evidence_changed:
                    changed = True
                    model.embedding_status = ProductEmbeddingStatus.NOT_DONE.value
                    model.embedding_generation += EMBEDDING_GENERATION_INCREMENT
                    model.embedding_lease_owner = None
                    model.embedding_lease_until = None
                    model.error_code = None
                    model.embedded_at = None
            persisted.append(model)

        if changed:
            product.embedding_status = ProductEmbeddingStatus.NOT_DONE.value
            product.updated_at = timestamp
            await self._invalidate_product_profile_locked(product.id, timestamp)
        return persisted

    async def _invalidate_product_profile_locked(
        self,
        product_id: UUID,
        timestamp: datetime,
    ) -> None:
        """全文语义输入变化时，在同一事务使当前派生画像及元数据失效。"""
        await invalidate_product_category_analysis_locked(
            self._session,
            product_id,
            timestamp,
            new_id=self._new_id,
        )
        profile = await self._session.scalar(
            select(ProductProfileModel)
            .where(ProductProfileModel.product_id == product_id)
            .with_for_update()
        )
        if profile is None:
            self._session.add(
                ProductProfileModel(
                    id=self._new_id(),
                    product_id=product_id,
                    status=ProductProfileStatus.DIRTY.value,
                    generation=INITIAL_EMBEDDING_GENERATION,
                    source_fingerprint=None,
                    comprehensive_text=None,
                    extractor_model=None,
                    rerank_model=None,
                    prompt_version=None,
                    lease_owner=None,
                    lease_until=None,
                    failure_stage=None,
                    error_code=None,
                    embedded_at=None,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )
            return
        await self._session.execute(
            delete(ProductProfileFeatureModel).where(
                ProductProfileFeatureModel.profile_id == profile.id
            )
        )
        await self._session.execute(
            delete(ProductProfileEmbeddingModel).where(
                ProductProfileEmbeddingModel.profile_id == profile.id
            )
        )
        profile.status = ProductProfileStatus.DIRTY.value
        profile.generation += EMBEDDING_GENERATION_INCREMENT
        profile.source_fingerprint = None
        profile.comprehensive_text = None
        profile.extractor_model = None
        profile.rerank_model = None
        profile.prompt_version = None
        profile.lease_owner = None
        profile.lease_until = None
        profile.failure_stage = None
        profile.error_code = None
        profile.embedded_at = None
        profile.updated_at = timestamp

    async def _replace_specifications_locked(
        self,
        product: ProductModel,
        specifications: tuple[ProductSpecificationData, ...],
        timestamp: datetime,
    ) -> list[ProductSpecificationModel]:
        """调用方持有产品锁和事务时，整体替换确定性 KV 参数。"""
        await self._session.execute(
            delete(ProductSpecificationModel).where(
                ProductSpecificationModel.product_id == product.id
            )
        )
        persisted: list[ProductSpecificationModel] = []
        for data in specifications:
            model = ProductSpecificationModel(
                id=self._new_id(),
                product_id=product.id,
                spec_name=data.spec_name,
                value_text=data.value_text,
                value_json=data.value_json,
                fact_status=data.fact_status.value,
                source_refs=self._source_references_json(data.source_refs),
                created_at=timestamp,
                updated_at=timestamp,
            )
            self._session.add(model)
            persisted.append(model)
        product.updated_at = timestamp
        return persisted

    @staticmethod
    def _validate_product_batch(products: tuple[ProductData, ...]) -> None:
        """确保一次原子创建只处理同一文档和同一份 MinIO 派生产物。"""
        if not products:
            raise InvalidProductError("Product batch must not be empty")
        document_ids = {item.document_id for item in products}
        source_keys = {item.source_object_key for item in products}
        source_hashes = {item.source_hash for item in products}
        if len(document_ids) != 1 or len(source_keys) != 1 or len(source_hashes) != 1:
            raise InvalidProductError(
                "Product batch must share one document version and source artifact"
            )
        identities = tuple((item.name, item.model) for item in products)
        if len(set(identities)) != len(identities):
            raise InvalidProductError("Product batch contains duplicate identities")

    @staticmethod
    def _validate_semantic_batch(
        semantic_texts: tuple[ProductSemanticTextData, ...],
    ) -> tuple[ProductSemanticTextData, ...]:
        """拒绝空集合，并要求产品内序号从一开始连续。"""
        if not semantic_texts:
            raise InvalidProductError("Product semantic text batch must not be empty")
        ordered = tuple(sorted(semantic_texts, key=lambda item: item.sequence_no))
        sequences = tuple(item.sequence_no for item in ordered)
        if sequences != tuple(range(1, len(ordered) + 1)):
            raise InvalidProductError(
                "Semantic document sequences must be contiguous and start at one"
            )
        return ordered

    async def _find_locked_identity(self, data: ProductData) -> ProductModel | None:
        condition = ProductModel.model.is_(None)
        if data.model is not None:
            condition = ProductModel.model == data.model
        return await self._session.scalar(
            select(ProductModel)
            .where(
                ProductModel.document_id == data.document_id,
                ProductModel.name == data.name,
                condition,
            )
            .with_for_update()
        )

    @staticmethod
    def _require_idempotent_match(model: ProductModel, data: ProductData) -> None:
        actual = (
            model.category_id,
            model.category_level,
            model.document_id,
            model.name,
            model.model,
            model.source_object_key,
            model.source_hash,
            model.status,
        )
        expected = (
            None,
            None,
            data.document_id,
            data.name,
            data.model,
            data.source_object_key,
            data.source_hash,
            data.status.value,
        )
        if actual != expected:
            raise ProductPersistenceConflictError(
                "Existing document product does not match idempotent input"
            )

    async def _get_locked_product(self, product_id: UUID) -> ProductModel:
        model = await self._session.scalar(
            select(ProductModel)
            .where(ProductModel.id == product_id)
            .with_for_update()
        )
        if model is None:
            raise InvalidProductError("Product does not exist")
        return model

    async def _get_locked_semantic(
        self,
        product_id: UUID,
        sequence_no: int,
    ) -> ProductSemanticTextModel:
        model = await self._session.scalar(
            select(ProductSemanticTextModel)
            .where(
                ProductSemanticTextModel.product_id == product_id,
                ProductSemanticTextModel.sequence_no == sequence_no,
            )
            .with_for_update()
        )
        if model is None:
            raise InvalidProductError("Product semantic text does not exist")
        return model

    @staticmethod
    def _validate_embedding_writeback(*, sequence_no: int, source_hash: str) -> str:
        if sequence_no < 1:
            raise InvalidProductError("Semantic document sequence must be positive")
        normalized_hash = source_hash.strip().lower()
        if SHA256_HEX_PATTERN.fullmatch(normalized_hash) is None:
            raise InvalidProductError("Embedding source hash is invalid")
        return normalized_hash

    @staticmethod
    def _aggregate_embedding_status(
        statuses: tuple[str, ...],
    ) -> ProductEmbeddingStatus:
        if statuses and all(
            status == ProductEmbeddingStatus.DONE.value for status in statuses
        ):
            return ProductEmbeddingStatus.DONE
        return ProductEmbeddingStatus.NOT_DONE

    @staticmethod
    def _source_references_json(
        references: tuple[ProductSourceReference, ...],
    ) -> list[dict[str, object]]:
        return [reference.model_dump(mode="json") for reference in references]

    @staticmethod
    def _parse_source_references(
        payload: list[dict[str, object]],
    ) -> tuple[ProductSourceReference, ...]:
        try:
            return tuple(ProductSourceReference.model_validate(item) for item in payload)
        except (ValidationError, TypeError) as error:
            raise PersistenceError("Stored product source reference is invalid") from error

    @staticmethod
    def _to_product(model: ProductModel) -> Product:
        try:
            return Product(
                id=model.id,
                category_id=model.category_id,
                category_level=model.category_level,
                document_id=model.document_id,
                name=model.name,
                model=model.model,
                source_object_key=model.source_object_key,
                source_hash=model.source_hash,
                status=model.status,
                embedding_status=model.embedding_status,
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
        except ValidationError as error:
            raise PersistenceError("Stored product is invalid") from error

    @classmethod
    def _to_semantic_text(
        cls,
        model: ProductSemanticTextModel,
    ) -> ProductSemanticText:
        try:
            semantic = ProductSemanticText(
                id=model.id,
                product_id=model.product_id,
                sequence_no=model.sequence_no,
                semantic_text=model.semantic_text,
                source_refs=cls._parse_source_references(model.source_refs),
                embedding_model=model.embedding_model,
                embedding_dimension=model.embedding_dimension,
                es_document_id=model.es_document_id,
                embedding_status=model.embedding_status,
                embedding_generation=model.embedding_generation,
                error_code=model.error_code,
                embedded_at=model.embedded_at,
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
        except ValidationError as error:
            raise PersistenceError("Stored product semantic text is invalid") from error
        if semantic.source_hash != model.source_hash:
            raise PersistenceError("Stored product semantic text hash is inconsistent")
        return semantic

    @classmethod
    def _to_specification(
        cls,
        model: ProductSpecificationModel,
    ) -> ProductSpecification:
        try:
            return ProductSpecification(
                id=model.id,
                product_id=model.product_id,
                spec_name=model.spec_name,
                value_text=model.value_text,
                value_json=model.value_json,
                fact_status=model.fact_status,
                source_refs=cls._parse_source_references(model.source_refs),
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
        except ValidationError as error:
            raise PersistenceError("Stored product specification is invalid") from error
