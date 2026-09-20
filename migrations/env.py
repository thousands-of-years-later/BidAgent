from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.infrastructure.db.base import Base
from app.infrastructure.db.models.bid_document import BidDocumentModel
from app.infrastructure.db.models.bid_document_section import (
    BidDocumentSectionAnalysisModel,
)
from app.infrastructure.db.models.bid_device_library import (
    BidDeviceLibraryExtractionModel,
    TenderDeviceFactModel,
    TenderDeviceModel,
)
from app.infrastructure.db.models.bid_device_category_classification import (
    BidDeviceCategoryClassificationAnalysisModel,
    BidDeviceCategoryClassificationRunModel,
    BidDeviceCategoryHumanReviewModel,
)
from app.infrastructure.db.models.bid_device_product_compliance import (
    BidDeviceProductComplianceAnalysisModel,
    BidDeviceProductComplianceReviewModel,
    BidDeviceProductComplianceRunModel,
    BidDeviceProductComplianceStepModel,
    BidDeviceProductRequirementResultModel,
    BidDeviceProductTaskModel,
)
from app.infrastructure.db.models.category_profile import (
    ProductCategoryBoundaryModel,
    ProductCategoryFeatureModel,
    ProductCategoryModel,
)
from app.infrastructure.db.models.ori_document import OriDocumentModel
from app.infrastructure.db.models.product_document_scope import (
    ProductScopeAnalysisModel,
    ProductScopeAnalysisStepModel,
    ProductScopeHumanReviewModel,
)
from app.infrastructure.db.models.product_model_scope import (
    ProductModelScopeAnalysisModel,
)
from app.infrastructure.db.models.product import (
    ProductModel,
    ProductSemanticTextModel,
    ProductSpecificationModel,
)
from app.infrastructure.db.models.product_profile import (
    ProductProfileEmbeddingModel,
    ProductProfileFeatureModel,
    ProductProfileModel,
)
from app.infrastructure.db.models.product_category_classification import (
    ProductCategoryClassificationAnalysisModel,
    ProductCategoryClassificationRunModel,
    ProductCategoryHumanReviewModel,
)
from app.shared.config import get_settings


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """在没有活动数据库连接时执行迁移。"""
    context.configure(
        url=get_settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    """通过应用使用的同一个 asyncpg 驱动执行迁移。"""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = get_settings().database_url
    connectable = async_engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
