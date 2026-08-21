from __future__ import annotations

from app.domain.bid_document import BidDocumentType
from app.domain.ori_document import DocumentFormat
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.shared.constants import DOCUMENT_FORMAT_MAX_LENGTH


def test_bid_document_type_has_only_the_two_classified_values() -> None:
    assert tuple(item.value for item in BidDocumentType) == (
        "TENDER_DOCUMENT",
        "DEVICE_PARAMETER_DOCUMENT",
    )


def test_bid_document_file_format_is_required_and_database_constrained() -> None:
    table = BidDocumentModel.__table__
    constraint_texts = tuple(
        str(item.sqltext) for item in table.constraints if hasattr(item, "sqltext")
    )
    supported_values = ", ".join(
        f"'{file_format.value}'" for file_format in DocumentFormat
    )

    assert table.c.file_format.nullable is False
    assert table.c.file_format.type.length == DOCUMENT_FORMAT_MAX_LENGTH
    assert f"file_format IN ({supported_values})" in constraint_texts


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
