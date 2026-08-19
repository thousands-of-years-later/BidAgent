from __future__ import annotations

import pytest

from app.domain.category_profile import (
    BoundaryStatus,
    CategoryEmbeddingStatus,
    CategoryStatus,
)
from app.domain.product import ProductEmbeddingStatus, ProductStatus


@pytest.mark.parametrize(
    ("enum_type", "legacy_values"),
    (
        (CategoryStatus, ("DRAFT", "ACTIVE", "INACTIVE")),
        (BoundaryStatus, ("DRAFT", "ACTIVE", "INACTIVE")),
        (CategoryEmbeddingStatus, ("DIRTY", "READY", "FAILED", "NOT_APPLICABLE")),
        (ProductStatus, ("DRAFT", "ACTIVE", "INACTIVE")),
        (ProductEmbeddingStatus, ("DIRTY", "READY", "FAILED")),
    ),
)
def test_selected_persisted_status_enums_only_expose_done_or_not_done(
    enum_type: type[CategoryStatus]
    | type[BoundaryStatus]
    | type[CategoryEmbeddingStatus]
    | type[ProductStatus]
    | type[ProductEmbeddingStatus],
    legacy_values: tuple[str, ...],
) -> None:
    """已选业务状态统一为完成与未完成，旧值不可再进入新领域契约。"""
    assert tuple(item.value for item in enum_type) == ("DONE", "NOT_DONE")

    for legacy_value in legacy_values:
        with pytest.raises(ValueError):
            enum_type(legacy_value)
