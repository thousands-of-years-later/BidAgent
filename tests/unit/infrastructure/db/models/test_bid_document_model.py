from __future__ import annotations

from app.domain.bid_document import BidDocumentType
from app.infrastructure.db.models.bid_document import BidDocumentModel


def test_bid_document_type_has_only_the_two_classified_values() -> None:
    assert tuple(item.value for item in BidDocumentType) == (
        "TENDER_DOCUMENT",
        "DEVICE_PARAMETER_DOCUMENT",
    )


def test_bid_document_model_keeps_type_nullable_and_database_constrained() -> None:
    table = BidDocumentModel.__table__
    constraint_texts = tuple(
        str(item.sqltext) for item in table.constraints if hasattr(item, "sqltext")
    )

    assert table.c.document_type.nullable is True
    assert any(
        "document_type IS NULL" in text
        and "TENDER_DOCUMENT" in text
        and "DEVICE_PARAMETER_DOCUMENT" in text
        for text in constraint_texts
    )
    assert any(
        item.name == "uq_bid_documents_file_name_version"
        for item in table.constraints
    )
    assert any(
        item.name == "ix_bid_documents_file_name_hash" for item in table.indexes
    )
