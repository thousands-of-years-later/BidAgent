from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import delete, or_, select, update as sql_update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.product import Product, ProductEmbeddingStatus, ProductSemanticText
from app.domain.product_profile import (
    PRODUCT_PROFILE_PROMPT_VERSION,
    ProductProfile,
    ProductProfileEmbeddingMetadata,
    ProductProfileFailureStage,
    ProductProfileFeature,
    ProductProfileFeatureData,
    ProductProfileRetrievalEvidence,
    ProductProfileStatus,
    ProductProfileVectorType,
    ProductProfileWorkItem,
    build_product_profile_source_fingerprint,
    build_product_profile_sources,
)
from app.infrastructure.db.models.product import ProductModel, ProductSemanticTextModel
from app.infrastructure.db.models.product_profile import (
    PRODUCT_PROFILE_ERROR_CODE_MAX_LENGTH,
    PRODUCT_PROFILE_MODEL_MAX_LENGTH,
    PRODUCT_PROFILE_PROMPT_VERSION_MAX_LENGTH,
    ProductProfileEmbeddingModel,
    ProductProfileFeatureModel,
    ProductProfileModel,
)
from app.infrastructure.db.repositories.product_repository import (
    SqlAlchemyProductRepository,
)
from app.shared.constants import EMBEDDING_LEASE_OWNER_MAX_LENGTH
from app.shared.exceptions import (
    PersistenceError,
    ProductProfilePersistenceConflictError,
)


SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class SqlAlchemyProductProfileRepository:
    """以短事务管理画像提取、向量写回和当前全文快照一致性。"""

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

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ProductProfileWorkItem | None:
        """跳锁领取一个全文向量 READY 且画像待处理的 Product。"""
        normalized_worker = self._validate_lease(worker_id, lease_until)
        claim_time = self._now()
        try:
            async with self._session.begin():
                while True:
                    profile = await self._session.scalar(
                        select(ProductProfileModel)
                        .join(ProductModel, ProductModel.id == ProductProfileModel.product_id)
                        .where(
                            ProductModel.embedding_status
                            == ProductEmbeddingStatus.DONE.value,
                            ProductProfileModel.status.in_(
                                (
                                    ProductProfileStatus.DIRTY.value,
                                    ProductProfileStatus.VECTOR_DIRTY.value,
                                )
                            ),
                            or_(
                                ProductProfileModel.lease_until.is_(None),
                                ProductProfileModel.lease_until < claim_time,
                            ),
                        )
                        .order_by(ProductProfileModel.updated_at, ProductProfileModel.id)
                        .with_for_update(skip_locked=True)
                        .limit(1)
                    )
                    if profile is None:
                        return None
                    product = await self._session.scalar(
                        select(ProductModel).where(ProductModel.id == profile.product_id)
                    )
                    semantic_models = list(
                        (
                            await self._session.scalars(
                                select(ProductSemanticTextModel)
                                .where(
                                    ProductSemanticTextModel.product_id
                                    == profile.product_id
                                )
                                .order_by(ProductSemanticTextModel.sequence_no)
                            )
                        ).all()
                    )
                    if product is None or not semantic_models:
                        raise PersistenceError(
                            "READY product profile task has no current semantic snapshot"
                        )
                    semantics = tuple(
                        SqlAlchemyProductRepository._to_semantic_text(item)
                        for item in semantic_models
                    )
                    if any(
                        item.embedding_status is not ProductEmbeddingStatus.DONE
                        for item in semantics
                    ):
                        raise PersistenceError(
                            "READY product contains a non-ready semantic vector"
                        )
                    fingerprint = build_product_profile_source_fingerprint(semantics)
                    if (
                        profile.status == ProductProfileStatus.VECTOR_DIRTY.value
                        and profile.source_fingerprint != fingerprint
                    ):
                        await self._invalidate_locked(profile, claim_time)
                        continue

                    feature_models = await self._load_features(profile.id)
                    profile.lease_owner = normalized_worker
                    profile.lease_until = lease_until
                    await self._session.flush()
                    result = ProductProfileWorkItem(
                        profile=self._to_profile(profile, product, feature_models),
                        semantic_texts=semantics,
                        source_fingerprint=fingerprint,
                    )
                    return result
        except SQLAlchemyError as error:
            raise PersistenceError("Product profile claim failed") from error

    async def save_extracted_profile(
        self,
        profile_id: UUID,
        *,
        worker_id: str,
        generation: int,
        source_fingerprint: str,
        features: tuple[ProductProfileFeatureData, ...],
        extractor_model: str,
        rerank_model: str,
        prompt_version: str = PRODUCT_PROFILE_PROMPT_VERSION,
    ) -> ProductProfile:
        """复核全文快照后原子保存五项画像，并进入画像向量待同步状态。"""
        normalized_worker = self._validate_worker_id(worker_id)
        fingerprint = self._validate_fingerprint(source_fingerprint)
        extractor = self._validate_model_name(extractor_model)
        reranker = self._validate_model_name(rerank_model)
        normalized_prompt = prompt_version.strip()
        if not normalized_prompt or len(normalized_prompt) > PRODUCT_PROFILE_PROMPT_VERSION_MAX_LENGTH:
            raise ValueError("product profile prompt version is invalid")
        sources = build_product_profile_sources(features)
        timestamp = self._now()
        try:
            async with self._session.begin():
                profile = await self._get_locked_profile(profile_id)
                self._require_claim(
                    profile,
                    expected_status=ProductProfileStatus.DIRTY,
                    worker_id=normalized_worker,
                    generation=generation,
                )
                product, semantics = await self._load_current_product_snapshot(
                    profile.product_id,
                    lock=True,
                )
                if build_product_profile_source_fingerprint(semantics) != fingerprint:
                    raise ProductProfilePersistenceConflictError(
                        "Product profile source snapshot changed during extraction"
                    )
                self._validate_feature_evidence(features, semantics)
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
                feature_models: list[ProductProfileFeatureModel] = []
                for feature in features:
                    model = ProductProfileFeatureModel(
                        id=self._new_id(),
                        profile_id=profile.id,
                        aspect=feature.aspect.value,
                        content=feature.content,
                        has_content=feature.has_content,
                        evidence_document_ids=list(feature.evidence_document_ids),
                        retrieval_evidence=[
                            item.model_dump(mode="json")
                            for item in feature.retrieval_evidence
                        ],
                        created_at=timestamp,
                        updated_at=timestamp,
                    )
                    self._session.add(model)
                    feature_models.append(model)
                profile.status = ProductProfileStatus.VECTOR_DIRTY.value
                profile.source_fingerprint = fingerprint
                profile.comprehensive_text = sources[
                    ProductProfileVectorType.综合画像
                ]
                profile.extractor_model = extractor
                profile.rerank_model = reranker
                profile.prompt_version = normalized_prompt
                profile.lease_owner = None
                profile.lease_until = None
                profile.failure_stage = None
                profile.error_code = None
                profile.embedded_at = None
                profile.updated_at = timestamp
                await self._session.flush()
                result = self._to_profile(profile, product, feature_models)
        except SQLAlchemyError as error:
            raise PersistenceError("Product profile extraction save failed") from error
        return result

    async def save_embedding_metadata(
        self,
        profile_id: UUID,
        metadata: tuple[ProductProfileEmbeddingMetadata, ...],
        *,
        worker_id: str,
        generation: int,
        source_fingerprint: str,
    ) -> ProductProfile:
        """画像 ES 六条均成功后，条件写回六类元数据并标记 READY。"""
        normalized_worker = self._validate_worker_id(worker_id)
        fingerprint = self._validate_fingerprint(source_fingerprint)
        by_type = self._validate_metadata(metadata, generation)
        timestamp = self._now()
        try:
            async with self._session.begin():
                profile = await self._get_locked_profile(profile_id)
                self._require_claim(
                    profile,
                    expected_status=ProductProfileStatus.VECTOR_DIRTY,
                    worker_id=normalized_worker,
                    generation=generation,
                )
                product, semantics = await self._load_current_product_snapshot(
                    profile.product_id,
                    lock=True,
                )
                if (
                    profile.source_fingerprint != fingerprint
                    or build_product_profile_source_fingerprint(semantics) != fingerprint
                ):
                    raise ProductProfilePersistenceConflictError(
                        "Product profile source snapshot changed during vector writeback"
                    )
                feature_models = await self._load_features(profile.id, lock=True)
                expected_sources = build_product_profile_sources(
                    tuple(self._to_feature(item) for item in feature_models)
                )
                for vector_type in ProductProfileVectorType:
                    item = by_type[vector_type]
                    if item.source_text != expected_sources[vector_type]:
                        raise ProductProfilePersistenceConflictError(
                            "Product profile embedding source is stale"
                        )
                    statement = insert(ProductProfileEmbeddingModel).values(
                        id=self._new_id(),
                        profile_id=profile.id,
                        vector_type=vector_type.value,
                        source_text=item.source_text,
                        source_hash=item.source_hash,
                        model_name=item.model_name,
                        dimension=item.dimension,
                        generation=item.generation,
                        created_at=timestamp,
                        updated_at=timestamp,
                    )
                    await self._session.execute(
                        statement.on_conflict_do_update(
                            constraint="uq_product_profile_embeddings_profile_vector",
                            set_={
                                "source_text": item.source_text,
                                "source_hash": item.source_hash,
                                "model_name": item.model_name,
                                "dimension": item.dimension,
                                "generation": item.generation,
                                "updated_at": timestamp,
                            },
                        )
                    )
                profile.status = ProductProfileStatus.READY.value
                profile.lease_owner = None
                profile.lease_until = None
                profile.failure_stage = None
                profile.error_code = None
                profile.embedded_at = timestamp
                profile.updated_at = timestamp
                await self._session.flush()
                result = self._to_profile(profile, product, feature_models)
        except SQLAlchemyError as error:
            raise PersistenceError("Product profile embedding save failed") from error
        return result

    async def renew_lease(
        self,
        profile_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool:
        normalized_worker = self._validate_lease(worker_id, lease_until)
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductProfileModel)
                    .where(
                        ProductProfileModel.id == profile_id,
                        ProductProfileModel.status.in_(
                            (
                                ProductProfileStatus.DIRTY.value,
                                ProductProfileStatus.VECTOR_DIRTY.value,
                            )
                        ),
                        ProductProfileModel.generation == generation,
                        ProductProfileModel.lease_owner == normalized_worker,
                    )
                    .values(lease_until=lease_until)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product profile lease renewal failed") from error
        return result.rowcount == 1

    async def release_lease(
        self,
        profile_id: UUID,
        worker_id: str,
        generation: int,
    ) -> bool:
        normalized_worker = self._validate_worker_id(worker_id)
        try:
            async with self._session.begin():
                result = await self._session.execute(
                    sql_update(ProductProfileModel)
                    .where(
                        ProductProfileModel.id == profile_id,
                        ProductProfileModel.status.in_(
                            (
                                ProductProfileStatus.DIRTY.value,
                                ProductProfileStatus.VECTOR_DIRTY.value,
                            )
                        ),
                        ProductProfileModel.generation == generation,
                        ProductProfileModel.lease_owner == normalized_worker,
                    )
                    .values(lease_owner=None, lease_until=None)
                )
        except SQLAlchemyError as error:
            raise PersistenceError("Product profile lease release failed") from error
        return result.rowcount == 1

    async def mark_failed(
        self,
        profile_id: UUID,
        *,
        worker_id: str,
        generation: int,
        stage: ProductProfileFailureStage,
        error_code: str,
    ) -> None:
        normalized_worker = self._validate_worker_id(worker_id)
        normalized_code = error_code.strip()
        if not normalized_code or len(normalized_code) > PRODUCT_PROFILE_ERROR_CODE_MAX_LENGTH:
            raise ValueError("product profile error code is invalid")
        timestamp = self._now()
        try:
            async with self._session.begin():
                profile = await self._get_locked_profile(profile_id)
                if (
                    profile.generation != generation
                    or profile.lease_owner != normalized_worker
                    or profile.status
                    not in (
                        ProductProfileStatus.DIRTY.value,
                        ProductProfileStatus.VECTOR_DIRTY.value,
                    )
                ):
                    raise ProductProfilePersistenceConflictError(
                        "Product profile failure writeback is stale"
                    )
                profile.status = ProductProfileStatus.FAILED.value
                profile.lease_owner = None
                profile.lease_until = None
                profile.failure_stage = stage.value
                profile.error_code = normalized_code
                profile.embedded_at = None
                profile.updated_at = timestamp
                await self._session.flush()
        except SQLAlchemyError as error:
            raise PersistenceError("Product profile failure save failed") from error

    async def _load_current_product_snapshot(
        self,
        product_id: UUID,
        *,
        lock: bool,
    ) -> tuple[ProductModel, tuple[ProductSemanticText, ...]]:
        product_query = select(ProductModel).where(ProductModel.id == product_id)
        semantic_query = (
            select(ProductSemanticTextModel)
            .where(ProductSemanticTextModel.product_id == product_id)
            .order_by(ProductSemanticTextModel.sequence_no)
        )
        if lock:
            product_query = product_query.with_for_update()
            semantic_query = semantic_query.with_for_update()
        product = await self._session.scalar(product_query)
        semantic_models = list((await self._session.scalars(semantic_query)).all())
        if (
            product is None
            or product.embedding_status != ProductEmbeddingStatus.DONE.value
            or not semantic_models
        ):
            raise ProductProfilePersistenceConflictError(
                "Product full-text vectors are no longer ready"
            )
        semantics = tuple(
            SqlAlchemyProductRepository._to_semantic_text(item)
            for item in semantic_models
        )
        if any(
            item.embedding_status is not ProductEmbeddingStatus.DONE
            for item in semantics
        ):
            raise ProductProfilePersistenceConflictError(
                "Product semantic vectors are no longer ready"
            )
        return product, semantics

    async def _get_locked_profile(self, profile_id: UUID) -> ProductProfileModel:
        profile = await self._session.scalar(
            select(ProductProfileModel)
            .where(ProductProfileModel.id == profile_id)
            .with_for_update()
        )
        if profile is None:
            raise ProductProfilePersistenceConflictError(
                "Product profile task does not exist"
            )
        return profile

    async def _load_features(
        self,
        profile_id: UUID,
        *,
        lock: bool = False,
    ) -> list[ProductProfileFeatureModel]:
        query = (
            select(ProductProfileFeatureModel)
            .where(ProductProfileFeatureModel.profile_id == profile_id)
            .order_by(ProductProfileFeatureModel.aspect)
        )
        if lock:
            query = query.with_for_update()
        return list((await self._session.scalars(query)).all())

    async def _invalidate_locked(
        self,
        profile: ProductProfileModel,
        timestamp: datetime,
    ) -> None:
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
        profile.generation += 1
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
        await self._session.flush()

    @staticmethod
    def _validate_feature_evidence(
        features: tuple[ProductProfileFeatureData, ...],
        semantics: tuple[ProductSemanticText, ...],
    ) -> None:
        """把最终引用和 rerank 证据再次限制在事务内复核后的当前全文快照。"""
        current_by_id = {item.es_document_id: item for item in semantics}
        for feature in features:
            reranked_ids = {
                item.document_id for item in feature.retrieval_evidence
            }
            if feature.has_content and (
                not reranked_ids
                or not set(feature.evidence_document_ids).issubset(reranked_ids)
            ):
                raise ProductProfilePersistenceConflictError(
                    "Product profile final evidence is outside rerank candidates"
                )
            for evidence in feature.retrieval_evidence:
                current = current_by_id.get(evidence.document_id)
                if (
                    current is None
                    or current.sequence_no != evidence.sequence_no
                    or current.source_hash != evidence.source_hash
                ):
                    raise ProductProfilePersistenceConflictError(
                        "Product profile retrieval evidence is outside current snapshot"
                    )

    @staticmethod
    def _require_claim(
        profile: ProductProfileModel,
        *,
        expected_status: ProductProfileStatus,
        worker_id: str,
        generation: int,
    ) -> None:
        if (
            profile.status != expected_status.value
            or profile.generation != generation
            or profile.lease_owner != worker_id
        ):
            raise ProductProfilePersistenceConflictError(
                "Product profile task lease or generation is stale"
            )

    @staticmethod
    def _validate_metadata(
        metadata: tuple[ProductProfileEmbeddingMetadata, ...],
        generation: int,
    ) -> dict[ProductProfileVectorType, ProductProfileEmbeddingMetadata]:
        by_type = {item.vector_type: item for item in metadata}
        if len(by_type) != len(metadata) or set(by_type) != set(ProductProfileVectorType):
            raise ValueError("profile embedding metadata must contain six vector types")
        if any(item.generation != generation for item in metadata):
            raise ValueError("profile embedding metadata generation is inconsistent")
        return by_type

    def _validate_lease(self, worker_id: str, lease_until: datetime) -> str:
        normalized = self._validate_worker_id(worker_id)
        if lease_until.tzinfo is None or lease_until <= self._now():
            raise ValueError("product profile lease deadline must be future aware datetime")
        return normalized

    @staticmethod
    def _validate_worker_id(worker_id: str) -> str:
        normalized = worker_id.strip()
        if not normalized or len(normalized) > EMBEDDING_LEASE_OWNER_MAX_LENGTH:
            raise ValueError("product profile worker id is invalid")
        return normalized

    @staticmethod
    def _validate_fingerprint(value: str) -> str:
        normalized = value.strip().lower()
        if SHA256_PATTERN.fullmatch(normalized) is None:
            raise ValueError("product profile source fingerprint is invalid")
        return normalized

    @staticmethod
    def _validate_model_name(value: str) -> str:
        normalized = value.strip()
        if not normalized or len(normalized) > PRODUCT_PROFILE_MODEL_MAX_LENGTH:
            raise ValueError("product profile model name is invalid")
        return normalized

    @staticmethod
    def _to_feature(model: ProductProfileFeatureModel) -> ProductProfileFeature:
        try:
            return ProductProfileFeature(
                id=model.id,
                profile_id=model.profile_id,
                aspect=model.aspect,
                content=model.content,
                has_content=model.has_content,
                evidence_document_ids=tuple(model.evidence_document_ids),
                retrieval_evidence=tuple(
                    ProductProfileRetrievalEvidence.model_validate(item)
                    for item in model.retrieval_evidence
                ),
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
        except (ValidationError, TypeError) as error:
            raise PersistenceError("Stored product profile feature is invalid") from error

    @classmethod
    def _to_profile(
        cls,
        profile: ProductProfileModel,
        product: ProductModel,
        features: list[ProductProfileFeatureModel],
    ) -> ProductProfile:
        return ProductProfile(
            id=profile.id,
            product=Product(
                id=product.id,
                category_id=product.category_id,
                category_level=product.category_level,
                document_id=product.document_id,
                name=product.name,
                model=product.model,
                source_object_key=product.source_object_key,
                source_hash=product.source_hash,
                status=product.status,
                embedding_status=product.embedding_status,
                created_at=product.created_at,
                updated_at=product.updated_at,
            ),
            status=profile.status,
            generation=profile.generation,
            source_fingerprint=profile.source_fingerprint,
            comprehensive_text=profile.comprehensive_text,
            features=tuple(cls._to_feature(item) for item in features),
            extractor_model=profile.extractor_model,
            rerank_model=profile.rerank_model,
            prompt_version=profile.prompt_version,
            failure_stage=profile.failure_stage,
            error_code=profile.error_code,
            embedded_at=profile.embedded_at,
            created_at=profile.created_at,
            updated_at=profile.updated_at,
        )
