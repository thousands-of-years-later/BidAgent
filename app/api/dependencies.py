from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.classify_product_document_scope import (
    GetProductScopeAnalysisHandler,
    RetryProductScopeAnalysisHandler,
    ReviewProductScopeAnalysisHandler,
    StartProductScopeAnalysisHandler,
)
from app.application.classify_product_model_scope import (
    DownloadProductModelScopeResultHandler,
    GetProductModelScopeAnalysisHandler,
    RetryProductModelScopeAnalysisHandler,
)
from app.application.ingest_document import UploadProductDocumentHandler
from app.application.ingest_bid_document import UploadBidDocumentHandler
from app.application.classify_bid_document_section import (
    GetBidDocumentSectionAnalysisHandler,
    RetryBidDocumentSectionAnalysisHandler,
)
from app.application.extract_bid_device_library import (
    GetBidDeviceFactsHandler,
    GetBidDeviceLibraryHandler,
    RetryBidDeviceLibraryHandler,
)
from app.application.classify_product_category import (
    GetProductCategoryClassificationHandler,
    GetProductCategoryClassificationHistoryHandler,
    ReviewProductCategoryClassificationHandler,
    RetryProductCategoryClassificationHandler,
)
from app.application.classify_bid_device_category import (
    GetBidDeviceCategoryClassificationHandler,
    GetBidDeviceCategoryClassificationHistoryHandler,
    ListBidDeviceCategoryClassificationsHandler,
    RetryBidDeviceCategoryClassificationHandler,
    ReviewBidDeviceCategoryClassificationHandler,
)
from app.application.manage_bid_device_product_compliance import (
    GetBidDeviceProductComplianceHandler,
    GetBidDeviceProductComplianceHistoryHandler,
    GetBidDeviceProductComplianceProductHandler,
    RetryBidDeviceProductComplianceHandler,
    ReviewBidDeviceProductComplianceHandler,
    StartBidDeviceProductComplianceHandler,
)
from app.infrastructure.db.repositories.ori_document_repository import (
    SqlAlchemyOriDocumentRepository,
)
from app.infrastructure.db.repositories.bid_document_repository import (
    SqlAlchemyBidDocumentRepository,
)
from app.infrastructure.db.repositories.bid_document_section_repository import (
    SqlAlchemyBidDocumentSectionAnalysisRepository,
)
from app.infrastructure.db.repositories.bid_device_library_repository import (
    SqlAlchemyBidDeviceLibraryRepository,
)
from app.infrastructure.db.repositories.product_scope_analysis_repository import (
    SqlAlchemyProductScopeAnalysisRepository,
)
from app.infrastructure.db.repositories.product_model_scope_analysis_repository import (
    SqlAlchemyProductModelScopeAnalysisRepository,
)
from app.infrastructure.db.repositories.product_category_classification_repository import (
    SqlAlchemyProductCategoryClassificationRepository,
)
from app.infrastructure.db.repositories.bid_device_category_classification_repository import (
    SqlAlchemyBidDeviceCategoryClassificationRepository,
)
from app.infrastructure.db.repositories.bid_device_product_compliance_repository import (
    SqlAlchemyBidDeviceProductComplianceRepository,
)
from app.infrastructure.db.session import get_database_session
from app.infrastructure.storage.minio_factory import build_minio_object_storage
from app.infrastructure.storage.product_model_scope_artifact_store import (
    MinioProductModelScopeArtifactStore,
)
from app.shared.config import Settings, get_settings


def get_upload_product_document_handler(
    session: AsyncSession = Depends(get_database_session),
    settings: Settings = Depends(get_settings),
) -> UploadProductDocumentHandler:
    """使用请求范围的基础设施组件组装上传用例。"""
    return UploadProductDocumentHandler(
        repository=SqlAlchemyOriDocumentRepository(session),
        object_storage=build_minio_object_storage(settings),
        max_upload_size_bytes=settings.product_document_max_upload_size_bytes,
        upload_chunk_size_bytes=settings.product_document_upload_chunk_size_bytes,
    )


def get_upload_bid_document_handler(
    session: AsyncSession = Depends(get_database_session),
    settings: Settings = Depends(get_settings),
) -> UploadBidDocumentHandler:
    """组装只持久化源文件、不启动解析任务的投标输入上传用例。"""
    return UploadBidDocumentHandler(
        repository=SqlAlchemyBidDocumentRepository(session),
        analysis_repository=SqlAlchemyBidDocumentSectionAnalysisRepository(session),
        device_library_repository=SqlAlchemyBidDeviceLibraryRepository(session),
        object_storage=build_minio_object_storage(settings),
        max_upload_size_bytes=settings.bid_document_max_upload_size_bytes,
        upload_chunk_size_bytes=settings.bid_document_upload_chunk_size_bytes,
    )


def get_bid_device_library_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceLibraryHandler:
    return GetBidDeviceLibraryHandler(SqlAlchemyBidDeviceLibraryRepository(session))


def get_bid_device_facts_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceFactsHandler:
    return GetBidDeviceFactsHandler(SqlAlchemyBidDeviceLibraryRepository(session))


def get_bid_device_library_retry_handler(
    session: AsyncSession = Depends(get_database_session),
) -> RetryBidDeviceLibraryHandler:
    return RetryBidDeviceLibraryHandler(SqlAlchemyBidDeviceLibraryRepository(session))


def get_bid_document_section_analysis_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDocumentSectionAnalysisHandler:
    return GetBidDocumentSectionAnalysisHandler(
        SqlAlchemyBidDocumentSectionAnalysisRepository(session)
    )


def get_bid_document_section_analysis_retry_handler(
    session: AsyncSession = Depends(get_database_session),
) -> RetryBidDocumentSectionAnalysisHandler:
    return RetryBidDocumentSectionAnalysisHandler(
        SqlAlchemyBidDocumentSectionAnalysisRepository(session)
    )


def get_start_product_scope_analysis_handler(
    session: AsyncSession = Depends(get_database_session),
) -> StartProductScopeAnalysisHandler:
    return StartProductScopeAnalysisHandler(
        SqlAlchemyOriDocumentRepository(session),
        SqlAlchemyProductScopeAnalysisRepository(session),
    )


def get_product_scope_analysis_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetProductScopeAnalysisHandler:
    return GetProductScopeAnalysisHandler(
        SqlAlchemyProductScopeAnalysisRepository(session)
    )


def get_product_scope_analysis_review_handler(
    session: AsyncSession = Depends(get_database_session),
) -> ReviewProductScopeAnalysisHandler:
    return ReviewProductScopeAnalysisHandler(
        SqlAlchemyProductScopeAnalysisRepository(session)
    )


def get_product_scope_analysis_retry_handler(
    session: AsyncSession = Depends(get_database_session),
) -> RetryProductScopeAnalysisHandler:
    return RetryProductScopeAnalysisHandler(
        SqlAlchemyProductScopeAnalysisRepository(session)
    )


def get_product_model_scope_analysis_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetProductModelScopeAnalysisHandler:
    return GetProductModelScopeAnalysisHandler(
        SqlAlchemyProductModelScopeAnalysisRepository(session)
    )


def get_product_model_scope_analysis_retry_handler(
    session: AsyncSession = Depends(get_database_session),
) -> RetryProductModelScopeAnalysisHandler:
    return RetryProductModelScopeAnalysisHandler(
        SqlAlchemyProductScopeAnalysisRepository(session),
        SqlAlchemyProductModelScopeAnalysisRepository(session),
    )


def get_product_model_scope_result_download_handler(
    session: AsyncSession = Depends(get_database_session),
    settings: Settings = Depends(get_settings),
) -> DownloadProductModelScopeResultHandler:
    storage = build_minio_object_storage(settings)
    artifact_store = MinioProductModelScopeArtifactStore(
        storage=storage,
        spooled_memory_bytes=settings.model_scope_spooled_memory_bytes,
        max_artifact_bytes=settings.model_scope_max_artifact_bytes,
    )
    return DownloadProductModelScopeResultHandler(
        SqlAlchemyProductScopeAnalysisRepository(session),
        SqlAlchemyProductModelScopeAnalysisRepository(session),
        artifact_store,
    )


def get_product_category_classification_query_handler(session: AsyncSession = Depends(get_database_session)) -> GetProductCategoryClassificationHandler:
    return GetProductCategoryClassificationHandler(SqlAlchemyProductCategoryClassificationRepository(session))


def get_product_category_classification_history_handler(session: AsyncSession = Depends(get_database_session)) -> GetProductCategoryClassificationHistoryHandler:
    return GetProductCategoryClassificationHistoryHandler(SqlAlchemyProductCategoryClassificationRepository(session))


def get_product_category_classification_review_handler(session: AsyncSession = Depends(get_database_session)) -> ReviewProductCategoryClassificationHandler:
    return ReviewProductCategoryClassificationHandler(SqlAlchemyProductCategoryClassificationRepository(session))


def get_product_category_classification_retry_handler(session: AsyncSession = Depends(get_database_session)) -> RetryProductCategoryClassificationHandler:
    return RetryProductCategoryClassificationHandler(SqlAlchemyProductCategoryClassificationRepository(session))


def get_bid_device_category_classification_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceCategoryClassificationHandler:
    return GetBidDeviceCategoryClassificationHandler(
        SqlAlchemyBidDeviceCategoryClassificationRepository(session)
    )


def get_bid_device_category_classification_list_handler(
    session: AsyncSession = Depends(get_database_session),
) -> ListBidDeviceCategoryClassificationsHandler:
    return ListBidDeviceCategoryClassificationsHandler(
        SqlAlchemyBidDeviceCategoryClassificationRepository(session)
    )


def get_bid_device_category_classification_history_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceCategoryClassificationHistoryHandler:
    return GetBidDeviceCategoryClassificationHistoryHandler(
        SqlAlchemyBidDeviceCategoryClassificationRepository(session)
    )


def get_bid_device_category_classification_review_handler(
    session: AsyncSession = Depends(get_database_session),
) -> ReviewBidDeviceCategoryClassificationHandler:
    return ReviewBidDeviceCategoryClassificationHandler(
        SqlAlchemyBidDeviceCategoryClassificationRepository(session)
    )


def get_bid_device_category_classification_retry_handler(
    session: AsyncSession = Depends(get_database_session),
) -> RetryBidDeviceCategoryClassificationHandler:
    return RetryBidDeviceCategoryClassificationHandler(
        SqlAlchemyBidDeviceCategoryClassificationRepository(session)
    )


def _product_compliance_repository(
    session: AsyncSession,
) -> SqlAlchemyBidDeviceProductComplianceRepository:
    return SqlAlchemyBidDeviceProductComplianceRepository(session)


def get_bid_device_product_compliance_start_handler(
    session: AsyncSession = Depends(get_database_session),
) -> StartBidDeviceProductComplianceHandler:
    return StartBidDeviceProductComplianceHandler(_product_compliance_repository(session))


def get_bid_device_product_compliance_query_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceProductComplianceHandler:
    return GetBidDeviceProductComplianceHandler(_product_compliance_repository(session))


def get_bid_device_product_compliance_product_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceProductComplianceProductHandler:
    return GetBidDeviceProductComplianceProductHandler(
        _product_compliance_repository(session)
    )


def get_bid_device_product_compliance_history_handler(
    session: AsyncSession = Depends(get_database_session),
) -> GetBidDeviceProductComplianceHistoryHandler:
    return GetBidDeviceProductComplianceHistoryHandler(
        _product_compliance_repository(session)
    )


def get_bid_device_product_compliance_review_handler(
    session: AsyncSession = Depends(get_database_session),
) -> ReviewBidDeviceProductComplianceHandler:
    return ReviewBidDeviceProductComplianceHandler(
        _product_compliance_repository(session)
    )


def get_bid_device_product_compliance_retry_handler(
    session: AsyncSession = Depends(get_database_session),
) -> RetryBidDeviceProductComplianceHandler:
    return RetryBidDeviceProductComplianceHandler(_product_compliance_repository(session))
