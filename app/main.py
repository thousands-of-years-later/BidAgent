from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from scalar_fastapi import get_scalar_api_reference

from app.api.bid_document import router as bid_document_router
from app.api.product import router as product_router
from app.api.product_scope import router as product_scope_router
from app.api.product_model_scope import router as product_model_scope_router
from app.api.product_category_classification import router as product_category_classification_router
from app.api.bid_device_category_classification import router as bid_device_category_classification_router
from app.api.bid_device_product_compliance import router as bid_device_product_compliance_router
from app.application.classify_product_document_scope import (
    ProductDocumentNotFoundError,
    ProductScopeAnalysisNotFoundError,
)
from app.application.classify_product_model_scope import (
    ProductModelScopeAnalysisNotFoundError,
    ProductModelScopeResultNotReadyError,
)
from app.application.ingest_bid_document import BidDocumentTypeConflictError
from app.application.classify_bid_document_section import (
    BidDocumentNotFoundError,
    BidDocumentSectionAnalysisConflictError,
    BidDocumentSectionAnalysisNotFoundError,
)
from app.application.extract_bid_device_library import (
    BidDeviceLibraryConflictError,
    BidDeviceLibraryNotFoundError,
)
from app.shared.exceptions import (
    FileTooLargeError,
    InvalidDocumentError,
    InvalidProductScopeReviewError,
    InvalidProductCategoryReviewError,
    ProductCategoryClassificationConflictError,
    ProductCategoryClassificationNotFoundError,
    BidDeviceCategoryClassificationConflictError,
    BidDeviceCategoryClassificationNotFoundError,
    BidDeviceProductComplianceConflictError,
    BidDeviceProductComplianceNotFoundError,
    InvalidBidDeviceProductComplianceError,
    InvalidBidDeviceCategoryReviewError,
    ObjectStorageUnavailableError,
    PersistenceError,
    ProductScopeAnalysisConflictError,
    ProductModelScopeAnalysisConflictError,
)


APPLICATION_TITLE = "BidAgent API"
APPLICATION_VERSION = "0.1.0"
SCALAR_ROUTE_PATH = "/scalar"


def create_app() -> FastAPI:
    """创建 FastAPI 应用并注册对外契约。"""
    app = FastAPI(
        title=APPLICATION_TITLE,
        version=APPLICATION_VERSION,
        docs_url=None,
        redoc_url=None,
    )
    app.include_router(product_router, prefix="/api/v1")
    app.include_router(bid_document_router, prefix="/api/v1")
    app.include_router(product_scope_router, prefix="/api/v1")
    app.include_router(product_model_scope_router, prefix="/api/v1")
    app.include_router(product_category_classification_router, prefix="/api/v1")
    app.include_router(bid_device_category_classification_router, prefix="/api/v1")
    app.include_router(bid_device_product_compliance_router, prefix="/api/v1")
    _register_exception_handlers(app)

    @app.get(SCALAR_ROUTE_PATH, include_in_schema=False)
    async def scalar_html() -> object:
        return get_scalar_api_reference(
            openapi_url=app.openapi_url,
            title=app.title,
        )

    return app


def _register_exception_handlers(app: FastAPI) -> None:
    async def invalid_upload_handler(
        request: Request, error: InvalidDocumentError | FileTooLargeError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(error)},
        )

    async def storage_unavailable_handler(
        request: Request, error: ObjectStorageUnavailableError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Object storage is temporarily unavailable"},
        )

    async def persistence_error_handler(
        request: Request, error: PersistenceError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Document metadata could not be saved"},
        )

    async def bid_document_type_conflict_handler(
        request: Request,
        error: BidDocumentTypeConflictError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(error)},
        )

    async def not_found_handler(
        request: Request,
        error: (
            ProductDocumentNotFoundError
            | ProductScopeAnalysisNotFoundError
            | ProductModelScopeAnalysisNotFoundError
            | ProductCategoryClassificationNotFoundError
            | BidDocumentNotFoundError
            | BidDocumentSectionAnalysisNotFoundError
            | BidDeviceLibraryNotFoundError
            | BidDeviceCategoryClassificationNotFoundError
            | BidDeviceProductComplianceNotFoundError
        ),
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(error)},
        )

    async def analysis_conflict_handler(
        request: Request,
        error: (
            ProductScopeAnalysisConflictError
            | ProductModelScopeAnalysisConflictError
            | InvalidProductScopeReviewError
            | ProductModelScopeResultNotReadyError
            | ProductCategoryClassificationConflictError
            | InvalidProductCategoryReviewError
            | BidDocumentSectionAnalysisConflictError
            | BidDeviceLibraryConflictError
            | BidDeviceCategoryClassificationConflictError
            | InvalidBidDeviceCategoryReviewError
            | BidDeviceProductComplianceConflictError
            | InvalidBidDeviceProductComplianceError
        ),
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": str(error)},
        )

    app.add_exception_handler(InvalidDocumentError, invalid_upload_handler)
    app.add_exception_handler(FileTooLargeError, invalid_upload_handler)
    app.add_exception_handler(ObjectStorageUnavailableError, storage_unavailable_handler)
    app.add_exception_handler(PersistenceError, persistence_error_handler)
    app.add_exception_handler(
        BidDocumentTypeConflictError,
        bid_document_type_conflict_handler,
    )
    app.add_exception_handler(ProductDocumentNotFoundError, not_found_handler)
    app.add_exception_handler(ProductScopeAnalysisNotFoundError, not_found_handler)
    app.add_exception_handler(ProductModelScopeAnalysisNotFoundError, not_found_handler)
    app.add_exception_handler(ProductCategoryClassificationNotFoundError, not_found_handler)
    app.add_exception_handler(BidDocumentNotFoundError, not_found_handler)
    app.add_exception_handler(BidDocumentSectionAnalysisNotFoundError, not_found_handler)
    app.add_exception_handler(BidDeviceLibraryNotFoundError, not_found_handler)
    app.add_exception_handler(
        BidDeviceCategoryClassificationNotFoundError,
        not_found_handler,
    )
    app.add_exception_handler(
        BidDeviceProductComplianceNotFoundError,
        not_found_handler,
    )
    app.add_exception_handler(ProductScopeAnalysisConflictError, analysis_conflict_handler)
    app.add_exception_handler(
        ProductModelScopeAnalysisConflictError,
        analysis_conflict_handler,
    )
    app.add_exception_handler(
        ProductModelScopeResultNotReadyError,
        analysis_conflict_handler,
    )
    app.add_exception_handler(InvalidProductScopeReviewError, analysis_conflict_handler)
    app.add_exception_handler(ProductCategoryClassificationConflictError, analysis_conflict_handler)
    app.add_exception_handler(InvalidProductCategoryReviewError, analysis_conflict_handler)
    app.add_exception_handler(
        BidDocumentSectionAnalysisConflictError,
        analysis_conflict_handler,
    )
    app.add_exception_handler(BidDeviceLibraryConflictError, analysis_conflict_handler)
    app.add_exception_handler(
        BidDeviceCategoryClassificationConflictError,
        analysis_conflict_handler,
    )
    app.add_exception_handler(
        InvalidBidDeviceCategoryReviewError,
        analysis_conflict_handler,
    )
    app.add_exception_handler(
        BidDeviceProductComplianceConflictError,
        analysis_conflict_handler,
    )
    app.add_exception_handler(
        InvalidBidDeviceProductComplianceError,
        analysis_conflict_handler,
    )


app = create_app()
