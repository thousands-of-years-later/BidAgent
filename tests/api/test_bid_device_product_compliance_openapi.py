from __future__ import annotations

from app.main import create_app


def test_scalar_openapi_contains_all_product_compliance_operations() -> None:
    paths = create_app().openapi()["paths"]
    base = (
        "/api/v1/bid-documents/{document_id}/device-library/"
        "devices/{device_id}/product-compliance"
    )

    assert set(paths[base]) >= {"post", "get"}
    assert "post" in paths[f"{base}/retry"]
    assert "get" in paths[f"{base}/products/{{product_id}}"]
    assert "get" in paths[
        f"{base}/products/{{product_id}}/requirements/{{fact_id}}/history"
    ]
    assert "put" in paths[
        f"{base}/products/{{product_id}}/requirements/{{fact_id}}/human-review"
    ]
