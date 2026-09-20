from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, replace
from uuid import UUID, uuid4

from app.agents.bid_device_library_output_schemas import (
    AtomicFactOutput,
    CrossReferenceVerdict,
    DeviceLineIdentificationOutput,
    DeviceLineResult,
    TableParameterVerdict,
)
from app.agents.bid_device_library_prompts import (
    BID_DEVICE_PROMPT_VERSIONS,
    FACT_SYSTEM_PROMPT,
    IDENTIFY_SYSTEM_PROMPT,
    TABLE_FACT_SYSTEM_PROMPT,
    build_fact_prompt,
    build_identify_prompt,
    build_table_fact_prompt,
    serialized_prompt_character_count,
)
from app.application.ports.bid_table_vision import (
    BidTableVision,
    DocxTableConversionError,
    TableVisualRenderError,
    TenderTableVisualImagePreparer,
    VisualTableImage,
)
from app.application.ports.bid_device_library_llm import (
    BidDeviceLibraryLLM,
    BidDeviceLLMOutputTruncatedError,
    BidDevicePromptSource,
)
from app.application.ports.bid_device_extraction_observer import (
    BidDeviceExtractionBranch,
    BidDeviceExtractionStage,
    BidDeviceExtractionStageEvent,
    BidDeviceExtractionStageObserver,
    NullBidDeviceExtractionStageObserver,
)
from app.application.ports.bid_device_library_repository import (
    BidDeviceLibraryRepository,
    TenderDeviceBundle,
)
from app.application.ports.bid_document_artifact_reader import BidDocumentArtifactReader
from app.application.ports.bid_document_repository import BidDocumentRepository
from app.application.ports.bid_document_section_analysis_repository import (
    BidDocumentSectionAnalysisRepository,
)
from app.application.ports.tender_typography import (
    TenderTypographyExtractor,
    TenderTypographyResult,
)
from app.business.bid_parsing.tender_device_library import (
    TenderAnnexTableBinding,
    TenderAnnexTableResolver,
    TenderCandidateLine,
    LocatedDocumentBlock,
    TenderContentRange,
    TenderDeviceCandidateExtractor,
    TenderDeviceContentSegmenter,
    TenderSectionBody,
    TenderSectionBodyExtractor,
    TenderSectionBoundaryError,
    TenderTableGridParser,
    TenderTableGrid,
    TenderTableGridSlicer,
    TenderCrossPageTableGrouper,
    TenderDeviceNameCellMatcher,
    TenderTableGroup,
    TenderTableLocator,
    TenderTableVisualRouter,
)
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
    normalize_device_name,
)
from app.shared.exceptions import PersistenceError
from app.shared.constants import (
    DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
    DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
)
from app.domain.bid_document import BidDocumentType
from app.domain.bid_document_section import BidDocumentSectionAnalysisStatus
from app.domain.document_ir import DocumentBlockType
from app.domain.ori_document import DocumentFormat


REVIEW_MULTIPLE_DEVICES = "MULTIPLE_DEVICES_IN_LINE"
REVIEW_NO_DEVICE = "NO_DEVICE_FOUND"
REVIEW_NO_FACTS = "NO_VALID_FACTS"
REVIEW_SECTION_BOUNDARY = "SECTION_BOUNDARY_UNRESOLVED"
REVIEW_TABLE_INVALID = "TABLE_GRID_INVALID"
REVIEW_TABLE_UNKNOWN = "TABLE_ASSESSMENT_UNKNOWN"
REVIEW_ANNEX_TABLE_MISSING = "ANNEX_TABLE_MISSING"
REVIEW_ANNEX_TABLE_SHARED = "ANNEX_TABLE_SHARED"
REVIEW_TABLE_VISION_DEVICE_UNKNOWN = "TABLE_VISION_DEVICE_UNKNOWN"
REVIEW_DOCX_TABLE_VISION_UNAVAILABLE = "DOCX_TABLE_VISION_UNAVAILABLE"
REVIEW_TABLE_VISUAL_SOURCE_UNRESOLVED = "TABLE_VISUAL_SOURCE_UNRESOLVED"
REVIEW_TABLE_VISUAL_PARAMETERS_UNKNOWN = "TABLE_VISUAL_PARAMETERS_UNKNOWN"
REVIEW_TABLE_DEVICE_ROW_CONFLICT = "TABLE_DEVICE_ROW_CONFLICT"
REVIEW_FACT_SOURCE_CONTRACT = "FACT_SOURCE_CONTRACT_REJECTED"
REVIEW_FACT_OUTPUT_TRUNCATED = "FACT_OUTPUT_TRUNCATED"


class BidDeviceLibraryNotFoundError(Exception):
    pass


class BidDeviceLibraryConflictError(Exception):
    pass


class BidDeviceLibraryExecutionError(Exception):
    """仅携带可持久化阶段和稳定错误码，不包含正文或 LLM 响应。"""

    def __init__(
        self,
        stage: BidDeviceLibraryFailureStage,
        error_code: str,
    ) -> None:
        super().__init__(error_code)
        self.stage = stage
        self.error_code = error_code


@dataclass(slots=True)
class _DeviceAggregate:
    name: str
    first_order: tuple[int, int]
    source_refs: list[TenderSourceReference] = field(default_factory=list)
    facts: list[tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]] = field(default_factory=list)
    complete: bool = True


@dataclass(frozen=True, slots=True)
class _FactAppendResult:
    """记录事实批次的有效数量、契约拒绝及不可继续细分的输出截断。"""

    fact_count: int
    contract_rejected: bool
    output_truncated: bool
    table_invalid: bool = False
    vision_used: bool = False
    visual_issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _ResolvedTableDeviceMarker:
    """统一表示关键词格或视觉模型给出的设备名位置及其原始来源。"""

    device_name: str
    row_index: int
    source_refs: tuple[TenderSourceReference, ...]


class RunBidDeviceLibraryExtractionHandler:
    """复用章节结论，从正文或表格生成严格原文设备事实库。"""

    def __init__(
        self,
        *,
        document_repository: BidDocumentRepository,
        section_repository: BidDocumentSectionAnalysisRepository,
        library_repository: BidDeviceLibraryRepository,
        artifact_reader: BidDocumentArtifactReader,
        typography_extractor: TenderTypographyExtractor,
        llm: BidDeviceLibraryLLM,
        vision: BidTableVision | None = None,
        visual_image_preparer: TenderTableVisualImagePreparer | None = None,
        prompt_batch_characters: int = DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
        fact_batch_max_fields: int = DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
        stage_observer: BidDeviceExtractionStageObserver | None = None,
    ) -> None:
        if prompt_batch_characters <= 0:
            raise ValueError("prompt batch character limit must be positive")
        if fact_batch_max_fields <= 0:
            raise ValueError("fact batch field limit must be positive")
        self._document_repository = document_repository
        self._section_repository = section_repository
        self._library_repository = library_repository
        self._artifact_reader = artifact_reader
        self._typography_extractor = typography_extractor
        self._llm = llm
        self._vision = vision
        self._visual_image_preparer = visual_image_preparer
        self._prompt_batch_characters = prompt_batch_characters
        self._fact_batch_max_fields = fact_batch_max_fields
        self._stage_observer = (
            stage_observer or NullBidDeviceExtractionStageObserver()
        )

    async def execute(
        self,
        extraction_id: UUID,
        *,
        worker_id: str,
        generation: int,
    ) -> BidDeviceLibraryExtraction:
        extraction = await self._library_repository.get_by_id(extraction_id)
        if extraction is None:
            raise BidDeviceLibraryNotFoundError("device library extraction does not exist")
        # 章节任务与设备库任务均以 document_id 保证一文档唯一，避免重复保存
        # 章节任务主键；领取任务时也使用同一关联规则。
        section = await self._section_repository.get_by_document_id(
            extraction.document_id
        )
        document = await self._document_repository.get_by_id(extraction.document_id)
        if section is None or document is None:
            raise BidDeviceLibraryNotFoundError("parent bid document analysis does not exist")
        if document.document_type is not BidDocumentType.TENDER_DOCUMENT:
            raise ValueError("device library requires a TENDER_DOCUMENT")
        if (
            section.status is not BidDocumentSectionAnalysisStatus.COMPLETED
            or section.selected_section_identifier is None
            or section.document_ir_object_key is None
        ):
            raise BidDeviceLibraryConflictError("section analysis is not completed")
        selected = next(
            (
                item
                for item in section.candidates
                if item.identifier == section.selected_section_identifier
            ),
            None,
        )
        if selected is None:
            self._observe_stage(BidDeviceExtractionStage.SECTION_BOUNDARY_UNRESOLVED)
            return await self._finalize_review(
                extraction, worker_id, generation, BidDeviceExtractionPath.TEXT_SEGMENTS,
                (REVIEW_SECTION_BOUNDARY,), ()
            )
        vision_used = False
        try:
            document_ir = await self._artifact_reader.load_document_ir(
                section.document_ir_object_key
            )
        except Exception as error:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.ARTIFACT,
                "DOCUMENT_IR_LOAD_FAILED",
            ) from error
        try:
            body = TenderSectionBodyExtractor().extract(document_ir, selected)
        except TenderSectionBoundaryError:
            self._observe_stage(BidDeviceExtractionStage.SECTION_BOUNDARY_UNRESOLVED)
            return await self._finalize_review(
                extraction, worker_id, generation, BidDeviceExtractionPath.TEXT_SEGMENTS,
                (REVIEW_SECTION_BOUNDARY,), ()
            )
        # 正文定位事件只发布页码与来源类别，不泄露章节正文、表格或 Prompt。
        self._stage_observer.observe(
            BidDeviceExtractionStageEvent(
                stage=BidDeviceExtractionStage.SECTION_BODY_LOCATED,
                start_page_number=body.blocks[0].physical_page_number,
                end_page_number=(
                    body.end_boundary.physical_page_number
                    if body.end_boundary is not None
                    else body.blocks[-1].physical_page_number
                ),
                start_source_kind=body.start_source_kind,
                end_source_kind=body.end_source_kind,
            )
        )
        if document.file_format is DocumentFormat.PDF:
            # 已确认 PDF 不判断粗体：不下载源 PDF，不读取字体元数据。
            typography = TenderTypographyResult()
        else:
            try:
                source_stream = await self._artifact_reader.open_source(document.object_key)
            except Exception as error:
                raise BidDeviceLibraryExecutionError(
                    BidDeviceLibraryFailureStage.ARTIFACT,
                    "SOURCE_DOCUMENT_LOAD_FAILED",
                ) from error
            try:
                try:
                    typography = self._typography_extractor.extract(
                        source_stream, document_ir, document.file_format
                    )
                except Exception as error:
                    raise BidDeviceLibraryExecutionError(
                        BidDeviceLibraryFailureStage.TYPOGRAPHY,
                        "TYPOGRAPHY_EXTRACTION_FAILED",
                    ) from error
            finally:
                source_stream.close()
        candidate_extractor = TenderDeviceCandidateExtractor()
        annex_candidates = candidate_extractor.extract_annex_candidates(body)
        self._stage_observer.observe(
            BidDeviceExtractionStageEvent(
                stage=BidDeviceExtractionStage.ANNEX_CANDIDATES_EXTRACTED,
                candidate_count=len(annex_candidates),
            )
        )
        try:
            annex_identifications = (
                await self._identify_candidates(annex_candidates)
                if annex_candidates
                else ()
            )
            if any(item.device_names for item in annex_identifications):
                path = BidDeviceExtractionPath.TABLE_FALLBACK
                self._observe_path(
                    BidDeviceExtractionBranch.ANNEX_TABLE,
                    path,
                    body,
                )
                aggregates, issues, vision_used = await self._extract_annex_table_path(
                    body,
                    annex_candidates,
                    annex_identifications,
                    document,
                )
            else:
                heading_candidates = (
                    candidate_extractor.extract_heading_bold_candidates(
                        body,
                        bold_lines=typography.bold_lines,
                    )
                )
                self._stage_observer.observe(
                    BidDeviceExtractionStageEvent(
                        stage=BidDeviceExtractionStage.HEADING_CANDIDATES_EXTRACTED,
                        candidate_count=len(heading_candidates),
                    )
                )
                heading_identifications = (
                    await self._identify_candidates(heading_candidates)
                    if heading_candidates
                    else ()
                )
                if any(item.device_names for item in heading_identifications):
                    path = BidDeviceExtractionPath.TEXT_SEGMENTS
                    self._observe_path(
                        BidDeviceExtractionBranch.HEADING_SEGMENTS,
                        path,
                        body,
                    )
                    aggregates, issues, vision_used = await self._extract_heading_path(
                        body,
                        heading_candidates,
                        heading_identifications,
                        document,
                    )
                else:
                    path = BidDeviceExtractionPath.TABLE_FALLBACK
                    self._observe_path(
                        BidDeviceExtractionBranch.TABLE_FALLBACK,
                        path,
                        body,
                    )
                    aggregates, issues, vision_used = await self._extract_table_fallback_path(
                        body,
                        document,
                    )
        except (BidDeviceLibraryExecutionError, PersistenceError):
            raise
        except Exception as error:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.LLM,
                "LLM_EXTRACTION_FAILED",
            ) from error
        issues = [*typography.review_issue_codes, *issues]
        bundles = self._build_bundles(extraction.id, aggregates, path)
        if not bundles and REVIEW_NO_DEVICE not in issues:
            issues.append(REVIEW_NO_DEVICE)
        status = (
            BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW
            if issues
            else BidDeviceLibraryStatus.COMPLETED
        )
        if status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW:
            return await self._library_repository.require_human_review(
                extraction.id,
                worker_id,
                generation,
                extraction_path=path,
                model_name=self._llm.model_name,
                vision_model_name=(
                    self._vision.model_name
                    if vision_used and self._vision is not None
                    else None
                ),
                prompt_versions=BID_DEVICE_PROMPT_VERSIONS,
                review_issues=tuple(dict.fromkeys(issues)),
                devices=bundles,
            )
        return await self._library_repository.finalize(
            extraction.id,
            worker_id,
            generation,
            status=status,
            extraction_path=path,
            model_name=self._llm.model_name,
            vision_model_name=(
                self._vision.model_name
                if vision_used and self._vision is not None
                else None
            ),
            prompt_versions=BID_DEVICE_PROMPT_VERSIONS,
            review_issues=tuple(dict.fromkeys(issues)),
            devices=bundles,
        )

    def _observe_stage(self, stage: BidDeviceExtractionStage) -> None:
        """发布不含业务正文的单一阶段事件。"""
        self._stage_observer.observe(BidDeviceExtractionStageEvent(stage=stage))

    def _observe_path(
        self,
        branch: BidDeviceExtractionBranch,
        extraction_path: BidDeviceExtractionPath,
        body: TenderSectionBody,
    ) -> None:
        """记录互斥分支及章节内表格数量，诊断信息不越过正文边界。"""
        table_count = sum(
            located.block.type is DocumentBlockType.TABLE
            for located in body.blocks
        )
        self._stage_observer.observe(
            BidDeviceExtractionStageEvent(
                stage=BidDeviceExtractionStage.PATH_SELECTED,
                branch=branch,
                extraction_path=extraction_path,
                table_count=table_count,
            )
        )

    async def _identify_candidates(
        self, candidates: tuple[TenderCandidateLine, ...]
    ) -> tuple[DeviceLineResult, ...]:
        results: list[DeviceLineResult] = []
        for batch in self._prompt_batches(
            candidates,
            IDENTIFY_SYSTEM_PROMPT,
            build_identify_prompt,
        ):
            output: DeviceLineIdentificationOutput = await self._llm.identify_device_lines(batch)
            by_id = {item.line_id: item for item in output.lines}
            results.extend(by_id[candidate.line_id] for candidate in batch)
        return tuple(results)

    async def _extract_annex_table_path(
        self,
        body: TenderSectionBody,
        candidates: tuple[TenderCandidateLine, ...],
        identifications: tuple[DeviceLineResult, ...],
        document,
    ) -> tuple[dict[str, _DeviceAggregate], list[str], bool]:
        """附表行命中设备后，只绑定其下方首表，不再混入其他候选路径。"""
        candidate_by_id = {candidate.line_id: candidate for candidate in candidates}
        bindings: dict[
            str,
            list[tuple[TenderCandidateLine, str, TenderAnnexTableBinding]],
        ] = {}
        visual_bindings: dict[
            str, list[tuple[TenderCandidateLine, str, LocatedDocumentBlock]]
        ] = {}
        issues: list[str] = []
        vision_used = False
        resolver = TenderAnnexTableResolver()
        for identification in identifications:
            if not identification.device_names:
                continue
            candidate = candidate_by_id[identification.line_id]
            if len(identification.device_names) != 1:
                issues.append(REVIEW_MULTIPLE_DEVICES)
                continue
            located = next(
                (
                    item for item in body.blocks
                    if item.block.id == candidate.source_ref.block_id
                    and item.block.type is DocumentBlockType.TABLE
                ),
                None,
            )
            if located is None:
                located = TenderTableLocator.first_after(body, candidate)
            if located is not None and TenderTableVisualRouter.requires_vision(
                located.block, document.file_format
            ):
                visual_bindings.setdefault(located.block.id, []).append(
                    (candidate, identification.device_names[0], located)
                )
                continue
            try:
                binding = resolver.first_after(body, candidate)
            except ValueError:
                issues.append(REVIEW_TABLE_INVALID)
                continue
            if binding is None:
                issues.append(REVIEW_ANNEX_TABLE_MISSING)
                continue
            bindings.setdefault(binding.binding_id, []).append(
                (candidate, identification.device_names[0], binding)
            )

        aggregates: dict[str, _DeviceAggregate] = {}
        for group in bindings.values():
            if len(group) != 1:
                # 同一表被多个附表设备声明时无法证明事实归属，整组拒绝自动提取。
                issues.append(REVIEW_ANNEX_TABLE_SHARED)
                continue
            candidate, device_name, binding = group[0]
            grid = binding.grid
            key = normalize_device_name(device_name)
            aggregate = aggregates.setdefault(
                key,
                _DeviceAggregate(
                    name=device_name,
                    first_order=(candidate.order, 0),
                ),
            )
            aggregate.source_refs.append(candidate.source_ref)
            append_result = await self._append_table_facts(
                aggregate,
                device_name,
                grid,
                preserve_device_row=False,
            )
            if append_result.contract_rejected:
                # JSON 或字段结构错误会立即到达这里；来源白名单或逐字原文错误则已在
                # LLM 适配器耗尽三次重试。两者均不能把不完整设备入库，仅标记本设备
                # 不完整并继续其他唯一绑定，使此前有效设备仍可原子发布。
                aggregate.complete = False
                issues.append(REVIEW_FACT_SOURCE_CONTRACT)
            if append_result.output_truncated:
                aggregate.complete = False
                issues.append(REVIEW_FACT_OUTPUT_TRUNCATED)
            if append_result.fact_count == 0:
                aggregate.complete = False
                issues.append(REVIEW_NO_FACTS)
        for entries in visual_bindings.values():
            first_candidate, first_name, located = entries[0]
            # 独立表题已唯一确定设备时提供归属提示；表内附表行或多个候选
            # 共用一表时由视觉模型自行逐设备识别，避免把整表参数错归给一台设备。
            known_device_name = (
                first_name
                if len(entries) == 1 and first_candidate.source_ref.table_row is None
                else None
            )
            _, visual_issues, used = await self._append_visual_table_facts(
                aggregates,
                located,
                document,
                known_device_name=known_device_name,
                first_order=(first_candidate.order, 0),
            )
            issues.extend(visual_issues)
            vision_used = vision_used or used
        return aggregates, issues, vision_used

    async def _extract_heading_path(
        self,
        body: TenderSectionBody,
        candidates: tuple[TenderCandidateLine, ...],
        identifications: tuple[DeviceLineResult, ...],
        document,
    ) -> tuple[dict[str, _DeviceAggregate], list[str], bool]:
        candidate_by_id = {candidate.line_id: candidate for candidate in candidates}
        markers = [item for item in identifications if item.device_names]
        aggregates: dict[str, _DeviceAggregate] = {}
        issues: list[str] = []
        vision_used = False
        segmenter = TenderDeviceContentSegmenter()
        for marker_index, marker in enumerate(markers):
            candidate = candidate_by_id[marker.line_id]
            next_candidate = (
                candidate_by_id[markers[marker_index + 1].line_id]
                if marker_index + 1 < len(markers)
                else None
            )
            if len(marker.device_names) != 1:
                issues.append(REVIEW_MULTIPLE_DEVICES)
                continue
            name = marker.device_names[0]
            key = normalize_device_name(name)
            aggregate = aggregates.setdefault(
                key,
                _DeviceAggregate(name=name, first_order=(candidate.order, 0)),
            )
            aggregate.source_refs.append(candidate.source_ref)
            content_range = segmenter.locate(body, candidate, next_candidate)
            append_result = await self._append_heading_content_facts(
                aggregate,
                name,
                body,
                content_range,
                document,
            )
            vision_used = vision_used or append_result.vision_used
            if append_result.contract_rejected:
                aggregate.complete = False
                issues.append(REVIEW_FACT_SOURCE_CONTRACT)
            if append_result.output_truncated:
                aggregate.complete = False
                issues.append(REVIEW_FACT_OUTPUT_TRUNCATED)
            if append_result.table_invalid:
                aggregate.complete = False
                issues.append(REVIEW_TABLE_INVALID)
            if append_result.visual_issues:
                aggregate.complete = False
                issues.extend(append_result.visual_issues)
            if append_result.fact_count == 0:
                aggregate.complete = False
                issues.append(REVIEW_NO_FACTS)
        return aggregates, issues, vision_used

    async def _extract_table_fallback_path(
        self,
        body: TenderSectionBody,
        document,
    ) -> tuple[dict[str, _DeviceAggregate], list[str], bool]:
        """按表组识别设备；PDF 仅在关键词证据不足时按需打开源文件。"""
        aggregates: dict[str, _DeviceAggregate] = {}
        issues: list[str] = []
        parser = TenderTableGridParser()
        grids_by_block_id: dict[str, TenderTableGrid] = {}
        visual_tables = []
        for located in body.blocks:
            if located.block.type is not DocumentBlockType.TABLE:
                continue
            if TenderTableVisualRouter.requires_vision(
                located.block, document.file_format
            ):
                visual_tables.append(located)
                continue
            try:
                grid = parser.parse(located.block)
            except ValueError:
                issues.append(REVIEW_TABLE_INVALID)
                continue
            # 单个 PDF 片段允许只有一行；跨页组合后才判断参数表是否具备表头和
            # 第二逻辑行。空片段无法提供组表表头，因此仍立即拒绝。
            if not grid.rows:
                issues.append(REVIEW_TABLE_INVALID)
                continue
            grids_by_block_id[located.block.id] = grid

        groups = TenderCrossPageTableGrouper().group(body, grids_by_block_id)
        vision_used = False
        source_stream = None
        try:
            work_items = [
                (group.fragments[0].located.order, None, group)
                for group in groups
            ]
            work_items.extend((located.order, located, None) for located in visual_tables)
            for _, visual_table, group in sorted(work_items, key=lambda item: item[0]):
                if visual_table is not None:
                    _, visual_issues, used = await self._append_visual_table_facts(
                        aggregates,
                        visual_table,
                        document,
                        known_device_name=None,
                        first_order=(visual_table.order, 0),
                    )
                    issues.extend(visual_issues)
                    vision_used = vision_used or used
                    continue
                assert group is not None
                grid = group.grid
                if len(grid.rows) < 2:
                    issues.append(REVIEW_TABLE_INVALID)
                    continue
                assessment = await self._llm.classify_table_header(grid)
                if assessment.verdict is TableParameterVerdict.UNKNOWN:
                    issues.append(REVIEW_TABLE_UNKNOWN)
                    continue
                if assessment.verdict is TableParameterVerdict.DOES_NOT_CONTAIN:
                    continue
                # 已确认是参数表后，只把第二逻辑行交给现有交叉引用判断。
                second_row = tuple(cell for cell in grid.rows[1] if cell.text.strip())
                if not second_row:
                    issues.append(REVIEW_TABLE_INVALID)
                    continue
                cross = await self._llm.detect_cross_reference(second_row)
                if cross.verdict is CrossReferenceVerdict.HAS_REFERENCE:
                    continue

                keyword_cells = TenderDeviceNameCellMatcher.find(grid)
                markers = await self._identify_keyword_table_devices(keyword_cells)
                if not keyword_cells or markers is None:
                    if document.file_format is not DocumentFormat.PDF:
                        issues.append(REVIEW_DOCX_TABLE_VISION_UNAVAILABLE)
                        continue
                    if self._vision is None:
                        raise BidDeviceLibraryExecutionError(
                            BidDeviceLibraryFailureStage.VISION,
                            "TABLE_VISION_NOT_CONFIGURED",
                        )
                    if source_stream is None:
                        try:
                            source_stream = await self._artifact_reader.open_source(
                                document.object_key
                            )
                        except Exception as error:
                            raise BidDeviceLibraryExecutionError(
                                BidDeviceLibraryFailureStage.ARTIFACT,
                                "SOURCE_DOCUMENT_LOAD_FAILED",
                            ) from error
                    else:
                        source_stream.seek(0)
                    try:
                        visual_output = await self._vision.identify_device_names(
                            source_stream,
                            group,
                        )
                    except Exception as error:
                        raise BidDeviceLibraryExecutionError(
                            BidDeviceLibraryFailureStage.VISION,
                            "TABLE_VISION_IDENTIFICATION_FAILED",
                        ) from error
                    vision_used = True
                    if not visual_output.devices:
                        # 空结果是业务未知；非法结构、位置或调用失败由视觉适配器抛错。
                        issues.append(REVIEW_TABLE_VISION_DEVICE_UNKNOWN)
                        continue
                    markers = self._visual_table_devices(group, visual_output.devices)

                resolved_markers, row_conflict = self._resolve_table_marker_rows(markers)
                if row_conflict:
                    issues.append(REVIEW_TABLE_DEVICE_ROW_CONFLICT)
                    continue
                retained_rows = TenderTableGridSlicer.prefer_later_adjacent_rows(
                    tuple(marker.row_index for marker in resolved_markers)
                )
                retained_row_set = set(retained_rows)
                retained_markers = tuple(
                    marker
                    for marker in resolved_markers
                    if marker.row_index in retained_row_set
                )
                if not retained_markers:
                    issues.append(REVIEW_TABLE_VISION_DEVICE_UNKNOWN)
                    continue
                slices = TenderTableGridSlicer.slice_by_device_rows(grid, retained_rows)
                first_order = group.fragments[0].located.order
                for marker, table_slice in zip(retained_markers, slices):
                    key = normalize_device_name(marker.device_name)
                    aggregate = aggregates.setdefault(
                        key,
                        _DeviceAggregate(
                            name=marker.device_name,
                            first_order=(first_order, marker.row_index),
                        ),
                    )
                    aggregate.source_refs.extend(marker.source_refs)
                    append_result = await self._append_table_facts(
                        aggregate,
                        marker.device_name,
                        table_slice,
                        preserve_device_row=True,
                    )
                    if append_result.contract_rejected:
                        aggregate.complete = False
                        issues.append(REVIEW_FACT_SOURCE_CONTRACT)
                    if append_result.output_truncated:
                        aggregate.complete = False
                        issues.append(REVIEW_FACT_OUTPUT_TRUNCATED)
                    if append_result.fact_count == 0:
                        aggregate.complete = False
                        issues.append(REVIEW_NO_FACTS)
        finally:
            if source_stream is not None:
                source_stream.close()
        return aggregates, issues, vision_used

    async def _append_visual_table_facts(
        self,
        aggregates: dict[str, _DeviceAggregate],
        located,
        document,
        *,
        known_device_name: str | None,
        first_order: tuple[int, int],
    ) -> tuple[int, list[str], bool]:
        """只把视觉结果中可指回本次原文表格图片的参数写入设备聚合。"""
        if self._vision is None or self._visual_image_preparer is None:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.VISION,
                "TABLE_PARAMETER_VISION_NOT_CONFIGURED",
            )
        try:
            source_stream = await self._artifact_reader.open_source(document.object_key)
        except Exception as error:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.ARTIFACT,
                "SOURCE_DOCUMENT_LOAD_FAILED",
            ) from error
        try:
            try:
                images = await self._visual_image_preparer.prepare(
                    source_stream, located, document.file_format
                )
            except DocxTableConversionError as error:
                raise BidDeviceLibraryExecutionError(
                    BidDeviceLibraryFailureStage.VISION,
                    "DOCX_TABLE_CONVERSION_FAILED",
                ) from error
            except TableVisualRenderError as error:
                raise BidDeviceLibraryExecutionError(
                    BidDeviceLibraryFailureStage.VISION,
                    "TABLE_VISUAL_RENDER_FAILED",
                ) from error
            except ValueError:
                # 来源路径或 PDF bbox 不可信时保留业务未知，不猜测附近的表格。
                return 0, [REVIEW_TABLE_VISUAL_SOURCE_UNRESOLVED], False
            except Exception as error:
                raise BidDeviceLibraryExecutionError(
                    BidDeviceLibraryFailureStage.VISION,
                    "TABLE_VISUAL_RENDER_FAILED",
                ) from error
        finally:
            source_stream.close()
        if not images:
            return 0, [REVIEW_TABLE_VISUAL_SOURCE_UNRESOLVED], False
        try:
            output = await self._vision.extract_parameters(
                images, known_device_name=known_device_name
            )
        except Exception as error:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.VISION,
                "TABLE_VISION_PARAMETER_EXTRACTION_FAILED",
            ) from error

        image_by_source: dict[tuple[str, int], VisualTableImage] = {
            (image.source_block_id, image.rendered_page_number): image
            for image in images
        }
        fact_count = 0
        for device in output.devices:
            if (
                known_device_name is not None
                and normalize_device_name(device.device_name)
                != normalize_device_name(known_device_name)
            ):
                raise BidDeviceLibraryExecutionError(
                    BidDeviceLibraryFailureStage.VISION,
                    "TABLE_VISION_DEVICE_SOURCE_INVALID",
                )
            key = normalize_device_name(device.device_name)
            aggregate = aggregates.setdefault(
                key,
                _DeviceAggregate(name=known_device_name or device.device_name, first_order=first_order),
            )
            for fact in device.facts:
                image = image_by_source.get(
                    (fact.source_block_id, fact.rendered_page_number)
                )
                if image is None or image.source_block_id != located.block.id:
                    raise BidDeviceLibraryExecutionError(
                        BidDeviceLibraryFailureStage.VISION,
                        "TABLE_VISION_FACT_SOURCE_INVALID",
                    )
                source_ref = TenderSourceReference(
                    block_id=located.block.id,
                    source_pointer=located.block.source.source_pointer,
                    physical_page_number=image.original_page_number,
                )
                aggregate.source_refs.append(source_ref)
                source_id = (
                    f"visual:{located.block.id}:p{fact.rendered_page_number}:"
                    f"f{fact_count}"
                )
                atomic_fact = AtomicFactOutput(
                    kind=fact.kind,
                    key_text=fact.key_text,
                    value_text=fact.value_text,
                    statement_text=fact.statement_text,
                    source_ids=(source_id,),
                )
                aggregate.facts.append(
                    (
                        atomic_fact,
                        {
                            source_id: BidDevicePromptSource(
                                source_id=source_id,
                                text=fact.evidence_text,
                                source_ref=source_ref,
                            )
                        },
                    )
                )
                fact_count += 1
        if fact_count == 0:
            return 0, [REVIEW_TABLE_VISUAL_PARAMETERS_UNKNOWN], True
        return fact_count, [], True

    async def _identify_keyword_table_devices(
        self,
        keyword_cells,
    ) -> tuple[_ResolvedTableDeviceMarker, ...] | None:
        """关键词格必须逐格得到唯一设备名；任一不确定时整组转视觉兜底。"""
        if not keyword_cells:
            return None
        output = await self._llm.identify_table_device_name_cells(keyword_cells)
        by_cell_id = {item.cell_id: item for item in output.cells}
        if set(by_cell_id) != {cell.cell_id for cell in keyword_cells}:
            raise ValueError("keyword cell output must cover every input exactly once")
        markers: list[_ResolvedTableDeviceMarker] = []
        for cell in keyword_cells:
            result = by_cell_id[cell.cell_id]
            if len(result.device_names) != 1 or cell.row <= 0:
                return None
            markers.append(
                _ResolvedTableDeviceMarker(
                    device_name=result.device_names[0],
                    row_index=cell.row,
                    source_refs=(cell.source_ref,),
                )
            )
        return tuple(markers)

    @staticmethod
    def _visual_table_devices(
        group: TenderTableGroup,
        devices,
    ) -> tuple[_ResolvedTableDeviceMarker, ...]:
        """把视觉局部位置映射回组合行，并保存不依赖 OCR 文本的行级来源。"""
        markers: list[_ResolvedTableDeviceMarker] = []
        for device in devices:
            fragment = group.fragment(device.source_block_id)
            row_index = group.global_row_index(
                device.source_block_id,
                device.source_row_index,
            )
            if fragment is None or row_index is None or row_index <= 0:
                raise ValueError("vision device position is outside table group")
            markers.append(
                _ResolvedTableDeviceMarker(
                    device_name=device.device_name,
                    row_index=row_index,
                    source_refs=(
                        TenderSourceReference(
                            block_id=fragment.block.id,
                            source_pointer=fragment.block.source.source_pointer,
                            physical_page_number=fragment.physical_page_number,
                            table_row=device.source_row_index,
                        ),
                    ),
                )
            )
        return tuple(markers)

    @staticmethod
    def _resolve_table_marker_rows(
        markers: tuple[_ResolvedTableDeviceMarker, ...],
    ) -> tuple[tuple[_ResolvedTableDeviceMarker, ...], bool]:
        """同一行只允许同一设备名；同名多来源合并后按行排序。"""
        by_row: dict[int, _ResolvedTableDeviceMarker] = {}
        for marker in markers:
            existing = by_row.get(marker.row_index)
            if existing is None:
                by_row[marker.row_index] = marker
                continue
            if normalize_device_name(existing.device_name) != normalize_device_name(
                marker.device_name
            ):
                return (), True
            by_row[marker.row_index] = _ResolvedTableDeviceMarker(
                device_name=existing.device_name,
                row_index=existing.row_index,
                source_refs=tuple((*existing.source_refs, *marker.source_refs)),
            )
        return tuple(sorted(by_row.values(), key=lambda item: item.row_index)), False

    async def _append_segment_facts(
        self,
        aggregate: _DeviceAggregate,
        device_name: str,
        sources: tuple[BidDevicePromptSource, ...],
    ) -> _FactAppendResult:
        """提取文本区间事实，并在输出截断时按完整来源行自适应缩小批次。"""
        fact_count = 0
        contract_rejected = False
        output_truncated = False
        pending_batches = list(
            self._prompt_batches(
                sources,
                FACT_SYSTEM_PROMPT,
                lambda items: build_fact_prompt(device_name, items),
                max_items=self._fact_batch_max_fields,
            )
        )
        batch_index = 0
        while batch_index < len(pending_batches):
            batch = pending_batches[batch_index]
            batch_index += 1
            try:
                output = await self._llm.extract_segment_facts(device_name, batch)
            except BidDeviceLLMOutputTruncatedError:
                # 每个来源行保持原子性；只有至少两行时才可二分。单行仍超限时不读取
                # 残缺 JSON，也不把一行文本切成无法准确回指的伪来源。
                if len(batch) < 2:
                    output_truncated = True
                    continue
                split_index = len(batch) // 2
                pending_batches[batch_index:batch_index] = [
                    batch[:split_index],
                    batch[split_index:],
                ]
                continue
            except ValueError:
                # 非长度类契约错误不可通过改小批次修复；设备保持不完整，其他设备和
                # 已验证批次仍可继续，最终由既有部分发布规则统一处理。
                contract_rejected = True
                continue
            source_map = {item.source_id: item for item in batch}
            valid_facts = self._without_device_name_only(device_name, output.facts)
            aggregate.facts.extend((fact, source_map) for fact in valid_facts)
            fact_count += len(valid_facts)
        return _FactAppendResult(
            fact_count=fact_count,
            contract_rejected=contract_rejected,
            output_truncated=output_truncated,
        )

    async def _append_heading_content_facts(
        self,
        aggregate: _DeviceAggregate,
        device_name: str,
        body: TenderSectionBody,
        content_range: TenderContentRange,
        document,
    ) -> _FactAppendResult:
        """按阅读顺序处理标题区间；段落与表格分别走各自的原子分批契约。"""
        text_sources: list[BidDevicePromptSource] = []
        fact_count = 0
        contract_rejected = False
        output_truncated = False
        table_invalid = False
        vision_used = False
        visual_issues: list[str] = []

        async def flush_text() -> None:
            """只在表格边界或区间结束时刷新，保持相邻段落原始顺序。"""
            nonlocal fact_count, contract_rejected, output_truncated
            if not text_sources:
                return
            sources = tuple(text_sources)
            text_sources.clear()
            result = await self._append_segment_facts(
                aggregate,
                device_name,
                sources,
            )
            fact_count += result.fact_count
            contract_rejected = contract_rejected or result.contract_rejected
            output_truncated = output_truncated or result.output_truncated

        for block_position, located in enumerate(body.blocks):
            if block_position < content_range.start_block_index:
                continue
            if block_position > content_range.end_block_index:
                continue
            if (
                block_position == content_range.end_block_index
                and content_range.end_line_index is None
            ):
                continue
            block = located.block
            if block.type in {
                DocumentBlockType.PAGE_NUMBER,
                DocumentBlockType.IMAGE,
                DocumentBlockType.INDEX,
            }:
                continue
            if block.type is DocumentBlockType.TABLE:
                # 表格必须按逻辑数据行计字段并重复表头，不能作为一个巨大的文本来源
                # 折叠进段落批次。先刷新此前段落，保证最终事实顺序仍与文档一致。
                await flush_text()
                if block_position >= content_range.end_block_index:
                    continue
                if TenderTableVisualRouter.requires_vision(block, document.file_format):
                    visual_aggregates = {normalize_device_name(device_name): aggregate}
                    visual_count, visual_issues_for_table, used = await self._append_visual_table_facts(
                        visual_aggregates,
                        located,
                        document,
                        known_device_name=device_name,
                        first_order=aggregate.first_order,
                    )
                    fact_count += visual_count
                    vision_used = vision_used or used
                    visual_issues.extend(visual_issues_for_table)
                    continue
                try:
                    grid = self._with_physical_page(
                        TenderTableGridParser().parse(block),
                        located.physical_page_number,
                    )
                except ValueError:
                    table_invalid = True
                    continue
                result = await self._append_table_facts(
                    aggregate,
                    device_name,
                    grid,
                    preserve_device_row=False,
                )
                fact_count += result.fact_count
                contract_rejected = contract_rejected or result.contract_rejected
                output_truncated = output_truncated or result.output_truncated
                continue
            for line_index, line in enumerate(block.text.splitlines()):
                if (
                    block_position == content_range.start_block_index
                    and line_index < content_range.start_line_index
                ):
                    continue
                if (
                    block_position == content_range.end_block_index
                    and content_range.end_line_index is not None
                    and line_index >= content_range.end_line_index
                ):
                    continue
                text = line.strip()
                if not text:
                    continue
                text_sources.append(
                    BidDevicePromptSource(
                        source_id=f"{block.id}:{line_index}",
                        text=text,
                        source_ref=TenderSourceReference(
                            block_id=block.id,
                            source_pointer=block.source.source_pointer,
                            physical_page_number=located.physical_page_number,
                            line_index=line_index,
                        ),
                    )
                )
        await flush_text()
        return _FactAppendResult(
            fact_count=fact_count,
            contract_rejected=contract_rejected,
            output_truncated=output_truncated,
            table_invalid=table_invalid,
            vision_used=vision_used,
            visual_issues=tuple(visual_issues),
        )

    async def _append_table_facts(
        self,
        aggregate: _DeviceAggregate,
        device_name: str,
        grid: TenderTableGrid,
        *,
        preserve_device_row: bool,
    ) -> _FactAppendResult:
        fact_count = 0
        contract_rejected = False
        output_truncated = False
        pending_batches = list(
            self._table_fact_batches(
                grid,
                device_name,
                preserve_device_row=preserve_device_row,
            )
        )
        batch_index = 0
        while batch_index < len(pending_batches):
            batch = pending_batches[batch_index]
            batch_index += 1
            try:
                output = await self._llm.extract_table_facts(device_name, batch)
            except BidDeviceLLMOutputTruncatedError:
                # 输入字符上限不能预知模型会把一个单元格拆成多少条原子事实。仅当服务端
                # 明确因输出额度停止时，按完整逻辑行二分当前批次，并继续沿用原表头和
                # 兜底路径的设备行；已截断内容从未通过 JSON 校验，因此不会形成重复事实。
                smaller_batches = self._split_truncated_table_fact_batch(
                    batch,
                    preserve_device_row=preserve_device_row,
                )
                if not smaller_batches:
                    # 单个逻辑数据行仍超限时禁止拆单元格或猜测残缺 JSON，保留受限人工
                    # 复核结果；这与既有“单个逻辑行不可拆分”的来源契约一致。
                    output_truncated = True
                    continue
                pending_batches[batch_index:batch_index] = smaller_batches
                continue
            except ValueError:
                # 非长度类 ValueError 表示非法 JSON、输出结构，或已经耗尽三次重试的
                # 来源 ID/原文忠实度错误。缩小输入不能修复，继续后续批次但排除设备。
                contract_rejected = True
                continue
            source_map = {
                cell.cell_id: BidDevicePromptSource(
                    source_id=cell.cell_id,
                    text=cell.text,
                    source_ref=cell.source_ref,
                )
                for row in batch.rows
                for cell in row
            }
            valid_facts = self._without_device_name_only(device_name, output.facts)
            aggregate.facts.extend((fact, source_map) for fact in valid_facts)
            fact_count += len(valid_facts)
        return _FactAppendResult(
            fact_count=fact_count,
            contract_rejected=contract_rejected,
            output_truncated=output_truncated,
        )

    @staticmethod
    def _split_truncated_table_fact_batch(
        grid: TenderTableGrid,
        *,
        preserve_device_row: bool,
    ) -> tuple[TenderTableGrid, TenderTableGrid] | tuple[()]:
        """按完整数据行平分截断批次；表头及已绑定设备行在两批中重复。"""
        fixed_row_count = 2 if preserve_device_row else 1
        if len(grid.rows) <= fixed_row_count:
            return ()
        fixed_rows = grid.rows[:fixed_row_count]
        variable_rows = grid.rows[fixed_row_count:]
        if len(variable_rows) < 2:
            return ()
        split_index = len(variable_rows) // 2
        return (
            TenderTableGrid(
                block_id=grid.block_id,
                rows=(*fixed_rows, *variable_rows[:split_index]),
            ),
            TenderTableGrid(
                block_id=grid.block_id,
                rows=(*fixed_rows, *variable_rows[split_index:]),
            ),
        )

    @staticmethod
    def _without_device_name_only(
        device_name: str,
        facts: tuple[AtomicFactOutput, ...],
    ) -> tuple[AtomicFactOutput, ...]:
        normalized_name = normalize_device_name(device_name)
        return tuple(
            fact
            for fact in facts
            if not (
                fact.statement_text is not None
                and normalize_device_name(fact.statement_text) == normalized_name
            )
        )

    @staticmethod
    def _with_physical_page(
        grid: TenderTableGrid,
        physical_page_number: int | None,
    ) -> TenderTableGrid:
        """补齐标题区间表格单元格页码，同时保持原始单元格 ID 与定位不变。"""
        return TenderTableGrid(
            block_id=grid.block_id,
            rows=tuple(
                tuple(
                    replace(
                        cell,
                        source_ref=cell.source_ref.model_copy(
                            update={
                                "physical_page_number": physical_page_number,
                            }
                        ),
                    )
                    for cell in row
                )
                for row in grid.rows
            ),
        )

    def _build_bundles(self, extraction_id, aggregates, path):
        bundles: list[TenderDeviceBundle] = []
        valid = sorted(
            (item for item in aggregates.values() if item.complete and item.facts),
            key=lambda item: item.first_order,
        )
        for device_sequence, aggregate in enumerate(valid, start=1):
            device_id = uuid4()
            facts: list[TenderDeviceFact] = []
            # 表头和设备名上下文会在多个批次中重复，模型可能据此返回完全相同的
            # 事实。只在内容与完整来源 ID 集合都一致时去重，避免误删同键异值或
            # 来自文档不同位置的重复要求。
            deduplicated_facts = self._deduplicate_facts(aggregate.facts)
            for sequence, (fact, source_map) in enumerate(deduplicated_facts, start=1):
                refs = tuple(source_map[source_id].source_ref for source_id in fact.source_ids)
                facts.append(
                    TenderDeviceFact(
                        id=uuid4(),
                        device_id=device_id,
                        sequence_no=sequence,
                        kind=fact.kind,
                        key_text=fact.key_text,
                        value_text=fact.value_text,
                        statement_text=fact.statement_text,
                        fact_status=BidDeviceFactStatus.CONFIRMED,
                        extraction_path=path,
                        source_refs=refs,
                    )
                )
            self._mark_conflicts(facts)
            device = TenderDevice(
                id=device_id,
                extraction_id=extraction_id,
                name=aggregate.name,
                sequence_no=device_sequence,
                source_refs=tuple(self._deduplicate_refs(aggregate.source_refs)),
                fact_count=len(facts),
            )
            bundles.append(TenderDeviceBundle(device=device, facts=tuple(facts)))
        return tuple(bundles)

    @staticmethod
    def _mark_conflicts(facts: list[TenderDeviceFact]) -> None:
        values: dict[str, set[str]] = {}
        for fact in facts:
            if fact.kind is BidDeviceFactKind.KEY_VALUE:
                key = unicodedata.normalize("NFKC", fact.key_text or "").casefold()
                value = unicodedata.normalize("NFKC", fact.value_text or "").casefold()
                values.setdefault(key, set()).add(value)
        for index, fact in enumerate(facts):
            if fact.kind is BidDeviceFactKind.KEY_VALUE:
                key = unicodedata.normalize("NFKC", fact.key_text or "").casefold()
                if len(values.get(key, ())) > 1:
                    facts[index] = fact.model_copy(update={"fact_status": BidDeviceFactStatus.CONFLICT})

    @staticmethod
    def _deduplicate_refs(refs):
        seen = set()
        result = []
        for ref in refs:
            key = (ref.block_id, ref.source_pointer, ref.line_index, ref.table_row, ref.table_column)
            if key not in seen:
                seen.add(key)
                result.append(ref)
        return result

    def _prompt_batches(
        self,
        items,
        system_prompt,
        build_user_prompt,
        *,
        max_items: int | None = None,
    ):
        """按完整来源单位和完整序列化字符双阈值分批，任一阈值先到即刷新。"""
        batches = []
        current = []
        for item in items:
            proposed = tuple((*current, item))
            proposed_size = serialized_prompt_character_count(
                system_prompt,
                build_user_prompt(proposed),
            )
            if not current and proposed_size > self._prompt_batch_characters:
                raise ValueError("single bid device prompt item exceeds configured limit")
            item_limit_reached = (
                max_items is not None and len(current) >= max_items
            )
            if current and (
                item_limit_reached
                or proposed_size > self._prompt_batch_characters
            ):
                batches.append(tuple(current))
                current = [item]
                single_size = serialized_prompt_character_count(
                    system_prompt,
                    build_user_prompt(tuple(current)),
                )
                if single_size > self._prompt_batch_characters:
                    raise ValueError("single bid device prompt item exceeds configured limit")
            else:
                current.append(item)
        if current:
            batches.append(tuple(current))
        return tuple(batches)

    def _table_fact_batches(
        self,
        grid: TenderTableGrid,
        device_name: str,
        *,
        preserve_device_row: bool,
    ) -> tuple[TenderTableGrid, ...]:
        """事实提取始终保留表头；兜底切片还在每批重复设备名行。"""
        if not grid.rows:
            return ()
        header = grid.rows[0]
        if preserve_device_row:
            if len(grid.rows) < 2:
                raise ValueError("device table slice requires its device row")
            fixed_rows = (header, grid.rows[1])
            variable_rows = grid.rows[2:]
        else:
            fixed_rows = (header,)
            variable_rows = grid.rows[1:]

        def prompt_size(rows: tuple[tuple, ...]) -> int:
            candidate = TenderTableGrid(block_id=grid.block_id, rows=rows)
            return serialized_prompt_character_count(
                TABLE_FACT_SYSTEM_PROMPT,
                build_table_fact_prompt(device_name, candidate),
            )

        if not variable_rows:
            if prompt_size(fixed_rows) > self._prompt_batch_characters:
                raise ValueError("single table row exceeds configured prompt limit")
            return (TenderTableGrid(block_id=grid.block_id, rows=fixed_rows),)

        batches: list[TenderTableGrid] = []
        current_rows: list[tuple] = []
        for row in variable_rows:
            proposed_rows = (*fixed_rows, *current_rows, row)
            if not current_rows and prompt_size(proposed_rows) > self._prompt_batch_characters:
                raise ValueError("single table row exceeds configured prompt limit")
            field_limit_reached = (
                len(current_rows) >= self._fact_batch_max_fields
            )
            if current_rows and (
                field_limit_reached
                or prompt_size(proposed_rows) > self._prompt_batch_characters
            ):
                batches.append(
                    TenderTableGrid(
                        block_id=grid.block_id,
                        rows=(*fixed_rows, *current_rows),
                    )
                )
                current_rows = [row]
                if prompt_size((*fixed_rows, row)) > self._prompt_batch_characters:
                    raise ValueError("single table row exceeds configured prompt limit")
            else:
                current_rows.append(row)
        if current_rows:
            batches.append(
                TenderTableGrid(
                    block_id=grid.block_id,
                    rows=(*fixed_rows, *current_rows),
                )
            )
        return tuple(batches)

    @staticmethod
    def _deduplicate_facts(
        facts: list[
            tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]
        ],
    ) -> list[tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]]:
        """按事实原文与排序后的完整来源 ID 精确去重，并保留首次出现顺序。"""
        result: list[
            tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]
        ] = []
        seen: set[tuple[object, ...]] = set()
        for fact, source_map in facts:
            key = (
                fact.kind,
                fact.key_text,
                fact.value_text,
                fact.statement_text,
                tuple(sorted(fact.source_ids)),
            )
            if key in seen:
                continue
            seen.add(key)
            result.append((fact, source_map))
        return result

    async def _finalize_review(self, extraction, worker_id, generation, path, issues, devices):
        return await self._library_repository.require_human_review(
            extraction.id,
            worker_id,
            generation,
            extraction_path=path,
            model_name=self._llm.model_name,
            vision_model_name=None,
            prompt_versions=BID_DEVICE_PROMPT_VERSIONS,
            review_issues=issues,
            devices=devices,
        )


class GetBidDeviceLibraryHandler:
    def __init__(self, repository: BidDeviceLibraryRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID, offset: int, limit: int):
        extraction = await self._repository.get_by_document_id(document_id)
        if extraction is None:
            raise BidDeviceLibraryNotFoundError("device library extraction does not exist")
        total, devices = await self._repository.list_devices(extraction.id, offset, limit)
        return extraction, total, devices


class GetBidDeviceFactsHandler:
    def __init__(self, repository: BidDeviceLibraryRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID, device_id: UUID, offset: int, limit: int):
        extraction = await self._repository.get_by_document_id(document_id)
        if extraction is None:
            raise BidDeviceLibraryNotFoundError("device library extraction does not exist")
        total, facts = await self._repository.list_facts(
            extraction.id,
            device_id,
            offset,
            limit,
        )
        if total == 0:
            raise BidDeviceLibraryNotFoundError("device does not exist in this library")
        return total, facts


class RetryBidDeviceLibraryHandler:
    def __init__(self, repository: BidDeviceLibraryRepository) -> None:
        self._repository = repository

    async def execute(self, document_id: UUID) -> BidDeviceLibraryExtraction:
        extraction = await self._repository.get_by_document_id(document_id)
        if extraction is None:
            raise BidDeviceLibraryNotFoundError("device library extraction does not exist")
        if extraction.status is not BidDeviceLibraryStatus.FAILED:
            raise BidDeviceLibraryConflictError("only FAILED device library tasks can retry")
        return await self._repository.retry_failed(extraction.id)
