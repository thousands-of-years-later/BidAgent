from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.application.chunk_product_document import ChunkProductDocumentHandler
from app.application.ports.product_model_scope_artifact_store import (
    LoadedScopedDocument,
)
from app.domain.document_ir import (
    DocumentBlockSource,
    DocumentBlockType,
    DocumentPaginationKind,
)
from app.domain.product import (
    Product,
    ProductEmbeddingStatus,
    ProductKnowledgeData,
    ProductSemanticTextData,
    ProductSourceReference,
    ProductStatus,
)
from app.domain.product_model_scope import (
    ScopedBlockSourceReference,
    ScopedDocumentBlock,
    ScopedDocumentIR,
    ScopedDocumentPage,
)


NOW = datetime(2026, 8, 9, tzinfo=UTC)
SOURCE_HASH = "a" * 64
SOURCE_KEY = "product-scope/document/model-scope.json"


def _scoped(document_id: UUID) -> ScopedDocumentIR:
    source = DocumentBlockSource(
        artifact="content_list.json",
        source_pointer="/0",
        mineru_page_idx=0,
    )
    return ScopedDocumentIR(
        source_document_ir_schema_version="2.0",
        document_id=str(document_id),
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pagination_kind=DocumentPaginationKind.PHYSICAL,
        models=("M1", "M2"),
        pages=(
            ScopedDocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=(
                    ScopedDocumentBlock(
                        id="body",
                        type=DocumentBlockType.TEXT,
                        text="通用内容",
                        applicable_models=("M1", "M2"),
                        source_blocks=(
                            ScopedBlockSourceReference(
                                block_id="body",
                                source=source,
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )


def _product(document_id: UUID, model: str) -> Product:
    return Product(
        id=uuid4(),
        category_id=None,
        category_level=None,
        document_id=document_id,
        name="心电图机",
        model=model,
        source_object_key=SOURCE_KEY,
        source_hash=SOURCE_HASH,
        status=ProductStatus.DONE,
        embedding_status=ProductEmbeddingStatus.NOT_DONE,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeProductRepository:
    def __init__(self, products: tuple[Product, ...]) -> None:
        self.products = products
        self.saved: tuple[ProductKnowledgeData, ...] | None = None
        self.saved_document_id: UUID | None = None

    async def list_by_document(self, document_id: UUID) -> tuple[Product, ...]:
        return tuple(item for item in self.products if item.document_id == document_id)

    async def replace_document_knowledge(
        self,
        document_id: UUID,
        knowledge: tuple[ProductKnowledgeData, ...],
    ) -> tuple[ProductKnowledgeData, ...]:
        self.saved_document_id = document_id
        self.saved = knowledge
        return knowledge


class FakeArtifactStore:
    def __init__(self, loaded: LoadedScopedDocument) -> None:
        self.loaded = loaded
        self.keys: list[str] = []

    async def load_scoped_document(self, object_key: str) -> LoadedScopedDocument:
        self.keys.append(object_key)
        return self.loaded


class FakeChunker:
    def __init__(self) -> None:
        self.mapping: dict[str, UUID] | None = None

    def build(
        self,
        document: ScopedDocumentIR,
        product_ids_by_model: dict[str, UUID],
    ) -> tuple[ProductKnowledgeData, ...]:
        self.mapping = product_ids_by_model
        source = ProductSourceReference(
            block_id="body",
            source_pointer="/0",
            physical_page_number=1,
        )
        return tuple(
            ProductKnowledgeData(
                product_id=product_ids_by_model[model],
                semantic_texts=(
                    ProductSemanticTextData(
                        sequence_no=1,
                        semantic_text=f"标题路径：\n正文：\n{model}",
                        source_refs=(source,),
                    ),
                ),
            )
            for model in document.models
        )


@pytest.mark.asyncio
async def test_handler_loads_once_validates_models_and_atomically_saves_all_products() -> None:
    document_id = uuid4()
    products = (_product(document_id, "M1"), _product(document_id, "M2"))
    repository = FakeProductRepository(products)
    artifact_store = FakeArtifactStore(
        LoadedScopedDocument(document=_scoped(document_id), source_hash=SOURCE_HASH)
    )
    chunker = FakeChunker()
    handler = ChunkProductDocumentHandler(repository, artifact_store, chunker)

    result = await handler.execute(document_id)

    assert artifact_store.keys == [SOURCE_KEY]
    assert chunker.mapping == {"M1": products[0].id, "M2": products[1].id}
    assert repository.saved_document_id == document_id
    assert repository.saved is not None
    assert result.product_count == 2
    assert result.semantic_text_count == 2
    assert result.specification_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_hash", ["b" * 64, "a" * 63 + "b"])
async def test_handler_rejects_artifact_hash_mismatch_without_database_write(
    invalid_hash: str,
) -> None:
    document_id = uuid4()
    repository = FakeProductRepository(
        (_product(document_id, "M1"), _product(document_id, "M2"))
    )
    handler = ChunkProductDocumentHandler(
        repository,
        FakeArtifactStore(
            LoadedScopedDocument(
                document=_scoped(document_id),
                source_hash=invalid_hash,
            )
        ),
        FakeChunker(),
    )

    with pytest.raises(ValueError, match="hash"):
        await handler.execute(document_id)

    assert repository.saved is None


@pytest.mark.asyncio
async def test_handler_rejects_incomplete_model_product_mapping() -> None:
    document_id = uuid4()
    repository = FakeProductRepository((_product(document_id, "M1"),))
    handler = ChunkProductDocumentHandler(
        repository,
        FakeArtifactStore(
            LoadedScopedDocument(
                document=_scoped(document_id),
                source_hash=SOURCE_HASH,
            )
        ),
        FakeChunker(),
    )

    with pytest.raises(ValueError, match="whitelist"):
        await handler.execute(document_id)

    assert repository.saved is None
