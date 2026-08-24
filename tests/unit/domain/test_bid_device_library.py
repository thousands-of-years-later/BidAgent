from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
)


def _reference() -> TenderSourceReference:
    return TenderSourceReference(
        block_id="p0001-cl0001",
        source_pointer="/1",
        physical_page_number=1,
        line_index=0,
    )


def test_fact_requires_exact_shape_and_source() -> None:
    kv = TenderDeviceFact(
        id=uuid4(),
        device_id=uuid4(),
        sequence_no=1,
        kind=BidDeviceFactKind.KEY_VALUE,
        key_text="用途",
        value_text="临床监护",
        fact_status=BidDeviceFactStatus.CONFIRMED,
        extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
        source_refs=(_reference(),),
    )
    statement = kv.model_copy(
        update={
            "kind": BidDeviceFactKind.STATEMENT,
            "key_text": None,
            "value_text": None,
            "statement_text": "适用于成人患者。",
        }
    )

    assert kv.fact_text == "用途：临床监护"
    assert statement.fact_text == "适用于成人患者。"

    with pytest.raises(ValidationError):
        TenderDeviceFact(
            id=uuid4(),
            device_id=uuid4(),
            sequence_no=1,
            kind=BidDeviceFactKind.KEY_VALUE,
            key_text="用途",
            value_text="临床监护",
            statement_text="不得同时存在",
            fact_status=BidDeviceFactStatus.CONFIRMED,
            extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
            source_refs=(_reference(),),
        )


def test_device_and_extraction_expose_partial_state() -> None:
    timestamp = datetime.now(UTC)
    extraction = BidDeviceLibraryExtraction(
        id=uuid4(),
        document_id=uuid4(),
        status=BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
        extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
        review_issues=("MULTIPLE_DEVICES_IN_MARKER",),
        version=1,
        generation=1,
        attempt_count=1,
        created_at=timestamp,
        updated_at=timestamp,
    )
    device = TenderDevice(
        id=uuid4(),
        extraction_id=extraction.id,
        name="监护仪",
        sequence_no=1,
        source_refs=(_reference(),),
        fact_count=2,
    )

    assert extraction.partial is True
    assert device.fact_count == 2


def test_completed_extraction_requires_path() -> None:
    timestamp = datetime.now(UTC)
    with pytest.raises(ValidationError):
        BidDeviceLibraryExtraction(
            id=uuid4(),
            document_id=uuid4(),
            status=BidDeviceLibraryStatus.COMPLETED,
            version=1,
            generation=1,
            attempt_count=1,
            created_at=timestamp,
            updated_at=timestamp,
        )


def test_visual_failure_stage_and_model_audit_are_supported() -> None:
    timestamp = datetime.now(UTC)
    extraction = BidDeviceLibraryExtraction(
        id=uuid4(),
        document_id=uuid4(),
        status=BidDeviceLibraryStatus.FAILED,
        vision_model_name="vision-model",
        failure_stage=BidDeviceLibraryFailureStage.VISION,
        error_code="TABLE_VISION_IDENTIFICATION_FAILED",
        version=1,
        generation=1,
        attempt_count=1,
        created_at=timestamp,
        updated_at=timestamp,
    )

    assert extraction.vision_model_name == "vision-model"
    assert extraction.failure_stage is BidDeviceLibraryFailureStage.VISION


def test_removed_redundant_fields_are_forbidden() -> None:
    timestamp = datetime.now(UTC)
    with pytest.raises(ValidationError):
        BidDeviceLibraryExtraction(
            id=uuid4(),
            document_id=uuid4(),
            section_analysis_id=uuid4(),
            status=BidDeviceLibraryStatus.WAITING_FOR_SECTION,
            version=1,
            generation=1,
            attempt_count=0,
            created_at=timestamp,
            updated_at=timestamp,
        )
    with pytest.raises(ValidationError):
        TenderDevice(
            id=uuid4(),
            extraction_id=uuid4(),
            name="监护仪",
            normalized_name="监护仪",
            sequence_no=1,
            source_refs=(_reference(),),
        )
