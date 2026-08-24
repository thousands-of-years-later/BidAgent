from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.application.ports.bid_device_library_repository import TenderDeviceBundle
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderSourceReference,
)
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
)
from app.infrastructure.db.repositories.bid_device_library_repository import (
    SqlAlchemyBidDeviceLibraryRepository,
)


SOURCE = TenderSourceReference(block_id="b1", source_pointer="/1", line_index=0)


def test_finalize_payload_rejects_non_contiguous_or_cross_task_devices() -> None:
    extraction_id = uuid4()
    device = TenderDevice(
        id=uuid4(),
        extraction_id=extraction_id,
        name="监护仪",
        sequence_no=2,
        source_refs=(SOURCE,),
    )

    with pytest.raises(ValueError, match="consecutive"):
        SqlAlchemyBidDeviceLibraryRepository._validate_final_payload(
            extraction_id,
            BidDeviceLibraryStatus.COMPLETED,
            (),
            (TenderDeviceBundle(device=device, facts=()),),
        )


def test_finalize_payload_still_rejects_transient_normalized_duplicates() -> None:
    extraction_id = uuid4()
    devices = tuple(
        TenderDeviceBundle(
            device=TenderDevice(
                id=uuid4(),
                extraction_id=extraction_id,
                name=name,
                sequence_no=sequence,
                source_refs=(SOURCE,),
            ),
            facts=(),
        )
        for sequence, name in enumerate(("监护仪", " 监护仪 "), start=1)
    )

    with pytest.raises(ValueError, match="normalized names"):
        SqlAlchemyBidDeviceLibraryRepository._validate_final_payload(
            extraction_id,
            BidDeviceLibraryStatus.COMPLETED,
            (),
            devices,
        )


def test_human_review_finalization_requires_review_evidence() -> None:
    with pytest.raises(ValueError, match="review issues"):
        SqlAlchemyBidDeviceLibraryRepository._validate_final_payload(
            uuid4(),
            BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
            (),
            (),
        )


def test_extraction_model_and_mapping_preserve_visual_audit() -> None:
    assert "vision_model_name" in BidDeviceLibraryExtractionModel.__table__.columns
    assert "document_ir_object_key" in BidDeviceLibraryExtractionModel.__table__.columns
    now = datetime.now(UTC)
    model = SimpleNamespace(
        id=uuid4(),
        document_id=uuid4(),
        status=BidDeviceLibraryStatus.COMPLETED.value,
        extraction_path=BidDeviceExtractionPath.TABLE_FALLBACK.value,
        llm_model_name="text-model",
        vision_model_name="vision-model",
        middle_json_object_key="device-parameter/middle.json",
        content_list_object_key="device-parameter/content_list.json",
        document_ir_object_key="device-parameter/document_ir-v2.0.json",
        prompt_versions={"table_device_vision": "2.0"},
        review_issues=[],
        failure_stage=None,
        error_code=None,
        version=2,
        generation=1,
        attempt_count=1,
        lease_owner=None,
        lease_until=None,
        created_at=now,
        updated_at=now,
    )

    extraction = SqlAlchemyBidDeviceLibraryRepository._to_extraction(model)

    assert extraction.vision_model_name == "vision-model"
    assert extraction.document_ir_object_key.endswith("document_ir-v2.0.json")
    assert BidDeviceLibraryStatus.QUEUED.value == "QUEUED"
    assert BidDeviceLibraryFailureStage.PARSER.value == "PARSER"
    assert BidDeviceLibraryFailureStage.VISION.value == "VISION"
