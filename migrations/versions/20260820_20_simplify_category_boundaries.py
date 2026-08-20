"""删除类别边界摘要字段，并按文档回写双方特征。 

修订版本：20260820_20
基于版本：20260820_19
创建时间：2026-08-20
"""
from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260820_20"
down_revision: str | Sequence[str] | None = "20260820_19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


BOUNDARY_TABLE_NAME = "product_category_boundaries"
CATEGORY_TABLE_NAME = "product_categories"
DROPPED_COLUMNS = ("key_difference", "shared_features")
KEY_DIFFERENCE_COLUMN_NAME = "key_difference"
SHARED_FEATURES_COLUMN_NAME = "shared_features"
DEFAULT_SEEDED_BOUNDARY_STATUS = "DONE"
STABLE_BOUNDARY_ID_NAMESPACE = "category-boundary:"

# 文档中的 A/B 是业务语义方向。写入时会按 UUID 规范顺序交换两侧数组。
DOCUMENT_BOUNDARIES: tuple[
    tuple[str, str, tuple[str, ...], tuple[str, ...]], ...
] = (
    (
        "心电采集终端",
        "动态监测设备与系统",
        ("数字心电图机或采集工作站", "十二/十八导联短时检查", "现场显示与报告"),
        (
            "以数小时至数日的连续或长程监测为核心",
            "Holter 或穿戴贴片",
            "连续记录与事件追踪",
            "实时或回顾性长程分析",
        ),
    ),
    (
        "动态监测设备与系统",
        "远程医疗服务体系",
        ("交付监测设备、连续数据与预警系统", "佩戴与连续采集", "监测周期和事件检测", "设备/系统运行"),
        ("交付医生判读、会诊和报告服务", "专家资源调度", "人工复核与会诊", "报告时效和服务质量"),
    ),
    (
        "AI智能心电分析",
        "远程医疗服务体系",
        ("算法推理和自动分析能力", "波形测量和异常识别", "算法输出", "可嵌入多类产品"),
        ("由医疗专业人员承担责任的诊断服务交付", "医生审核与会诊", "正式结果回传", "服务时效和质量保障"),
    ),
    (
        "心电信息化网络平台",
        "远程医疗服务体系",
        ("建设连接设备、机构和系统的基础平台", "接口、网络和数据中心", "业务流程编排", "设备及机构接入"),
        ("在平台之上提供专家判读与报告结果", "诊断医生和专家供给", "阅片会诊", "服务 SLA"),
    ),
    (
        "心电信息化网络平台",
        "心电数据服务与运营平台",
        ("优化临床检查和报告工作流", "申请、预约、采集、诊断、报告流程", "院内/区域临床协同", "HIS/LIS/EMR 接口"),
        ("面向跨机构数据治理、质控监管、认证和运营决策", "全域数据汇聚", "质控抽检与认证", "运营指标和科研数据管理"),
    ),
    (
        "心电信息化网络平台",
        "急救与临床中心解决方案",
        ("服务日常心电及电生理业务连接", "常规检查和报告共享", "设备联网", "区域诊断协同"),
        ("围绕胸痛、卒中、创伤等专病救治路径和关键时间节点", "绿色通道", "院前院内急救衔接", "时间节点与专病质控"),
    ),
    (
        "心电采集终端",
        "急救与临床中心解决方案",
        ("是急救流程中的单台采集硬件", "设备级功能", "短时心电检查", "单点部署"),
        ("覆盖院前分诊、绿色通道、专病救治和质控的完整方案", "端到端救治路径", "多学科资源协同", "关键节点和过程质量管理"),
    ),
    (
        "AI智能心电分析",
        "心电数据服务与运营平台",
        ("对心电波形进行诊断相关推理", "单份或单批波形识别", "诊断辅助", "算法模型输出"),
        ("对跨机构数据资产、质量和运营指标进行治理与分析", "跨机构数据汇聚", "质控与监管", "运营及科研数据管理"),
    ),
    (
        "急救与临床中心解决方案",
        "心电数据服务与运营平台",
        ("管理具体患者的时间敏感救治过程", "患者级救治路径", "急诊绿色通道", "关键时间节点"),
        ("管理跨病例、跨机构的数据质量和运营表现", "群体级指标", "质控抽检和认证", "监管与运营决策"),
    ),
)

# 降级所需的历史事实来自本迁移前的受控文档版本，绝不从新数组反推共有特征。
LEGACY_DOCUMENT_BOUNDARIES: tuple[
    tuple[str, str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...
] = (
    (
        "心电采集终端",
        "动态监测设备与系统",
        "心电采集终端 完成一次性或短时静息/急诊检查，动态监测设备与系统 以数小时至数日的连续或长程监测为核心。",
        ("采集心电信号", "生成可分析的数字心电数据", "可向平台上传"),
        ("数字心电图机或采集工作站", "十二/十八导联短时检查", "现场显示与报告"),
        ("Holter 或穿戴贴片", "连续记录与事件追踪", "实时或回顾性长程分析"),
    ),
    (
        "动态监测设备与系统",
        "远程医疗服务体系",
        "动态监测设备与系统 交付监测设备、连续数据与预警系统，远程医疗服务体系交付医生判读、会诊和报告服务。",
        ("院外或远程场景", "心电数据上传", "可使用 AI 辅助"),
        ("佩戴与连续采集", "监测周期和事件检测", "设备/系统运行"),
        ("专家资源调度", "人工复核与会诊", "报告时效和服务质量"),
    ),
    (
        "AI智能心电分析",
        "远程医疗服务体系",
        "智能心电分析是算法推理和自动分析能力，远程医疗服务体系是由医疗专业人员承担责任的诊断服务交付。",
        ("提高判读效率", "可生成报告辅助内容", "支持远程业务"),
        ("波形测量和异常识别", "算法输出", "可嵌入多类产品"),
        ("医生审核与会诊", "正式结果回传", "服务时效和质量保障"),
    ),
    (
        "心电信息化网络平台",
        "远程医疗服务体系",
        "心电信息化网络平台建设连接设备、机构和系统的基础平台，远程医疗服务体系在平台之上提供专家判读与报告结果。",
        ("远程心电数据流转", "基层与上级协同", "报告回传"),
        ("接口、网络和数据中心", "业务流程编排", "设备及机构接入"),
        ("诊断医生和专家供给", "阅片会诊", "服务 SLA"),
    ),
    (
        "心电信息化网络平台",
        "心电数据服务与运营平台",
        "心电信息化网络平台优化临床检查和报告工作流，心电数据服务与运营平台面向跨机构数据治理、质控监管、认证和运营决策。",
        ("数据接入与存储", "查询统计", "跨系统共享"),
        ("申请、预约、采集、诊断、报告流程", "院内/区域临床协同", "HIS/LIS/EMR 接口"),
        ("全域数据汇聚", "质控抽检与认证", "运营指标和科研数据管理"),
    ),
    (
        "心电信息化网络平台",
        "急救与临床中心解决方案",
        "心电信息化网络平台服务日常心电及电生理业务连接，急救与临床中心解决方案围绕胸痛、卒中、创伤等专病救治路径和关键时间节点。",
        ("多机构或多科室协同", "医疗数据传输", "流程管理"),
        ("常规检查和报告共享", "设备联网", "区域诊断协同"),
        ("绿色通道", "院前院内急救衔接", "时间节点与专病质控"),
    ),
    (
        "心电采集终端",
        "急救与临床中心解决方案",
        "心电采集终端 是急救流程中的单台采集硬件，急救与临床中心解决方案是覆盖院前分诊、绿色通道、专病救治和质控的完整方案。",
        ("急诊可使用", "心电数据采集和传输", "可支持 STEMI 初筛"),
        ("设备级功能", "短时心电检查", "单点部署"),
        ("端到端救治路径", "多学科资源协同", "关键节点和过程质量管理"),
    ),
    (
        "AI智能心电分析",
        "心电数据服务与运营平台",
        "智能心电分析对心电波形进行诊断相关推理，心电数据服务与运营平台对跨机构数据资产、质量和运营指标进行治理与分析。",
        ("使用心电数据", "包含自动分析", "可形成预警或统计结果"),
        ("单份或单批波形识别", "诊断辅助", "算法模型输出"),
        ("跨机构数据汇聚", "质控与监管", "运营及科研数据管理"),
    ),
    (
        "急救与临床中心解决方案",
        "心电数据服务与运营平台",
        "急救与临床中心解决方案管理具体患者的时间敏感救治过程，心电数据服务与运营平台管理跨病例、跨机构的数据质量和运营表现。",
        ("过程数据记录", "质量改进", "统计分析"),
        ("患者级救治路径", "急诊绿色通道", "关键时间节点"),
        ("群体级指标", "质控抽检和认证", "监管与运营决策"),
    ),
)

REQUIRED_CATEGORY_NAMES = tuple(
    sorted({name for boundary in DOCUMENT_BOUNDARIES for name in boundary[:2]})
)
EXPECTED_BOUNDARY_COUNT = len(DOCUMENT_BOUNDARIES)


def _sql_literal(value: str) -> str:
    """仅把受控迁移常量转为 PostgreSQL 文本字面量。"""
    return "'" + value.replace("'", "''") + "'"


def _text_array_sql(values: tuple[str, ...]) -> str:
    """将附件中的不可为空特征列表渲染为受控 text[] 常量。"""
    return "ARRAY[" + ", ".join(_sql_literal(value) for value in values) + "]::text[]"


def _document_boundary_values_sql() -> str:
    """以文档业务方向生成 SQL VALUES，后续由 UUID 规范化实际存储方向。"""
    return ",\n        ".join(
        "(" + ", ".join(
            (
                _sql_literal(category_a_name),
                _sql_literal(category_b_name),
                _text_array_sql(category_a_features),
                _text_array_sql(category_b_features),
            )
        ) + ")"
        for (
            category_a_name,
            category_b_name,
            category_a_features,
            category_b_features,
        ) in DOCUMENT_BOUNDARIES
    )


def _legacy_boundary_values_sql() -> str:
    """生成降级所需的受控历史边界 VALUES，不从当前数据推断任何字段。"""
    return ",\n        ".join(
        "(" + ", ".join(
            (
                _sql_literal(category_a_name),
                _sql_literal(category_b_name),
                _sql_literal(key_difference),
                _text_array_sql(shared_features),
                _text_array_sql(category_a_features),
                _text_array_sql(category_b_features),
            )
        ) + ")"
        for (
            category_a_name,
            category_b_name,
            key_difference,
            shared_features,
            category_a_features,
            category_b_features,
        ) in LEGACY_DOCUMENT_BOUNDARIES
    )


def _expected_pair_values_sql() -> str:
    """只生成类别名称对，供升级、降级前的未知边界保护校验共用。"""
    return ",\n        ".join(
        "(" + ", ".join((_sql_literal(category_a_name), _sql_literal(category_b_name))) + ")"
        for category_a_name, category_b_name, *_ in DOCUMENT_BOUNDARIES
    )


REQUIRED_CATEGORY_NAMES_SQL = ", ".join(
    _sql_literal(name) for name in REQUIRED_CATEGORY_NAMES
)
EXPECTED_PAIR_VALUES_SQL = _expected_pair_values_sql()
DOCUMENT_BOUNDARY_VALUES_SQL = _document_boundary_values_sql()
LEGACY_BOUNDARY_VALUES_SQL = _legacy_boundary_values_sql()

# 升级前允许少于九条受控边界（随后补入），但拒绝任何无法由附件解释的行。
PRECONDITION_SQL = f"""
DO $$
DECLARE
    actual_category_count integer;
    unknown_boundary_count integer;
BEGIN
    SELECT count(*)
    INTO actual_category_count
    FROM {CATEGORY_TABLE_NAME}
    WHERE name IN ({REQUIRED_CATEGORY_NAMES_SQL});

    IF actual_category_count <> {len(REQUIRED_CATEGORY_NAMES)} THEN
        RAISE EXCEPTION
            'Expected exactly {len(REQUIRED_CATEGORY_NAMES)} required categories, found %',
            actual_category_count;
    END IF;

    WITH expected_pairs(document_a_name, document_b_name) AS (
        VALUES
        {EXPECTED_PAIR_VALUES_SQL}
    )
    SELECT count(*)
    INTO unknown_boundary_count
    FROM {BOUNDARY_TABLE_NAME} AS boundaries
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_a
        ON category_a.id = boundaries.category_a_id
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_b
        ON category_b.id = boundaries.category_b_id
    WHERE NOT EXISTS (
        SELECT 1
        FROM expected_pairs
        WHERE (expected_pairs.document_a_name = category_a.name
               AND expected_pairs.document_b_name = category_b.name)
           OR (expected_pairs.document_a_name = category_b.name
               AND expected_pairs.document_b_name = category_a.name)
    );

    IF unknown_boundary_count <> 0 THEN
        RAISE EXCEPTION
            'Category boundary migration refuses % unknown boundary rows',
            unknown_boundary_count;
    END IF;
END $$;
""".strip()

UPSERT_BOUNDARIES_SQL = f"""
WITH document_boundaries(
    document_a_name,
    document_b_name,
    document_a_features,
    document_b_features
) AS (
    VALUES
        {DOCUMENT_BOUNDARY_VALUES_SQL}
), resolved_boundaries AS (
    SELECT
        LEAST(category_a.id, category_b.id) AS category_a_id,
        GREATEST(category_a.id, category_b.id) AS category_b_id,
        CASE
            WHEN category_a.id < category_b.id THEN document_a_features
            ELSE document_b_features
        END AS category_a_features,
        CASE
            WHEN category_a.id < category_b.id THEN document_b_features
            ELSE document_a_features
        END AS category_b_features
    FROM document_boundaries
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_a
        ON category_a.name = document_a_name
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_b
        ON category_b.name = document_b_name
)
INSERT INTO {BOUNDARY_TABLE_NAME} (
    id,
    category_a_id,
    category_b_id,
    category_a_features,
    category_b_features,
    status,
    created_at,
    updated_at
)
SELECT
    md5(
        '{STABLE_BOUNDARY_ID_NAMESPACE}'
        || category_a_id::text
        || ':'
        || category_b_id::text
    )::uuid,
    category_a_id,
    category_b_id,
    category_a_features,
    category_b_features,
    '{DEFAULT_SEEDED_BOUNDARY_STATUS}',
    CURRENT_TIMESTAMP,
    CURRENT_TIMESTAMP
FROM resolved_boundaries
ON CONFLICT (category_a_id, category_b_id) DO UPDATE
SET
    category_a_features = EXCLUDED.category_a_features,
    category_b_features = EXCLUDED.category_b_features,
    updated_at = CURRENT_TIMESTAMP
WHERE {BOUNDARY_TABLE_NAME}.category_a_features
          IS DISTINCT FROM EXCLUDED.category_a_features
   OR {BOUNDARY_TABLE_NAME}.category_b_features
          IS DISTINCT FROM EXCLUDED.category_b_features;
""".strip()

# 降级会重新创建旧字段，因此只允许表中恰好是本迁移管理的九条边界。
DOWNGRADE_PRECONDITION_SQL = f"""
DO $$
DECLARE
    actual_boundary_count integer;
    unknown_boundary_count integer;
BEGIN
    SELECT count(*) INTO actual_boundary_count FROM {BOUNDARY_TABLE_NAME};
    IF actual_boundary_count <> {EXPECTED_BOUNDARY_COUNT} THEN
        RAISE EXCEPTION
            'Category boundary downgrade requires exactly {EXPECTED_BOUNDARY_COUNT} rows, found %',
            actual_boundary_count;
    END IF;

    WITH expected_pairs(document_a_name, document_b_name) AS (
        VALUES
        {EXPECTED_PAIR_VALUES_SQL}
    )
    SELECT count(*)
    INTO unknown_boundary_count
    FROM {BOUNDARY_TABLE_NAME} AS boundaries
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_a
        ON category_a.id = boundaries.category_a_id
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_b
        ON category_b.id = boundaries.category_b_id
    WHERE NOT EXISTS (
        SELECT 1
        FROM expected_pairs
        WHERE (expected_pairs.document_a_name = category_a.name
               AND expected_pairs.document_b_name = category_b.name)
           OR (expected_pairs.document_a_name = category_b.name
               AND expected_pairs.document_b_name = category_a.name)
    );

    IF unknown_boundary_count <> 0 THEN
        RAISE EXCEPTION
            'Category boundary downgrade refuses % unknown boundary rows',
            unknown_boundary_count;
    END IF;
END $$;
""".strip()

RESTORE_LEGACY_BOUNDARIES_SQL = f"""
WITH legacy_boundaries(
    document_a_name,
    document_b_name,
    key_difference,
    shared_features,
    document_a_features,
    document_b_features
) AS (
    VALUES
        {LEGACY_BOUNDARY_VALUES_SQL}
), resolved_boundaries AS (
    SELECT
        LEAST(category_a.id, category_b.id) AS category_a_id,
        GREATEST(category_a.id, category_b.id) AS category_b_id,
        key_difference,
        shared_features,
        CASE
            WHEN category_a.id < category_b.id THEN document_a_features
            ELSE document_b_features
        END AS category_a_features,
        CASE
            WHEN category_a.id < category_b.id THEN document_b_features
            ELSE document_a_features
        END AS category_b_features
    FROM legacy_boundaries
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_a
        ON category_a.name = document_a_name
    INNER JOIN {CATEGORY_TABLE_NAME} AS category_b
        ON category_b.name = document_b_name
)
UPDATE {BOUNDARY_TABLE_NAME} AS boundaries
SET
    key_difference = resolved_boundaries.key_difference,
    shared_features = resolved_boundaries.shared_features,
    category_a_features = resolved_boundaries.category_a_features,
    category_b_features = resolved_boundaries.category_b_features,
    updated_at = CURRENT_TIMESTAMP
FROM resolved_boundaries
WHERE boundaries.category_a_id = resolved_boundaries.category_a_id
  AND boundaries.category_b_id = resolved_boundaries.category_b_id;
""".strip()


def upgrade() -> None:
    """删除废弃摘要字段，并用附件中的双方特征幂等覆盖九个类别对。"""
    op.execute(sa.text(PRECONDITION_SQL))
    for column_name in DROPPED_COLUMNS:
        op.drop_column(BOUNDARY_TABLE_NAME, column_name)
    op.execute(sa.text(UPSERT_BOUNDARIES_SQL))


def downgrade() -> None:
    """仅在九条受控边界仍完整时恢复可验证的旧字段与历史内容。"""
    op.execute(sa.text(DOWNGRADE_PRECONDITION_SQL))
    op.add_column(
        BOUNDARY_TABLE_NAME,
        sa.Column(KEY_DIFFERENCE_COLUMN_NAME, sa.Text(), nullable=True),
    )
    op.add_column(
        BOUNDARY_TABLE_NAME,
        sa.Column(
            SHARED_FEATURES_COLUMN_NAME,
            sa.ARRAY(sa.Text()),
            nullable=True,
        ),
    )
    op.execute(sa.text(RESTORE_LEGACY_BOUNDARIES_SQL))
    op.alter_column(
        BOUNDARY_TABLE_NAME,
        KEY_DIFFERENCE_COLUMN_NAME,
        nullable=False,
    )
    op.alter_column(
        BOUNDARY_TABLE_NAME,
        SHARED_FEATURES_COLUMN_NAME,
        nullable=False,
    )
