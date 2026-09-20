from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, replace
from uuid import UUID, uuid4

from app.agents.bid_device_library_output_schemas import (
    AtomicFactOutput,
    DeviceLineIdentificationOutput,
    DeviceLineResult,
)
from app.agents.bid_device_library_prompts import (
    DEVICE_PARAMETER_PROMPT_VERSIONS,
    DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT,
    FACT_SYSTEM_PROMPT,
    TABLE_FACT_SYSTEM_PROMPT,
    build_device_parameter_title_prompt,
    build_fact_prompt,
    build_table_fact_prompt,
    serialized_prompt_character_count,
)
from app.application.extract_bid_device_library import (
    BidDeviceLibraryExecutionError,
    BidDeviceLibraryNotFoundError,
    REVIEW_FACT_OUTPUT_TRUNCATED,
    REVIEW_FACT_SOURCE_CONTRACT,
    REVIEW_NO_DEVICE,
    REVIEW_NO_FACTS,
    REVIEW_TABLE_INVALID,
)
from app.application.ports.bid_device_library_llm import (
    BidDeviceLibraryLLM,
    BidDeviceLLMOutputTruncatedError,
    BidDevicePromptSource,
)
from app.application.ports.bid_device_library_repository import (
    BidDeviceLibraryRepository,
    TenderDeviceBundle,
)
from app.application.ports.bid_document_artifact_reader import (
    BidDocumentArtifactReader,
)
from app.application.ports.bid_document_repository import BidDocumentRepository
from app.application.ports.document_parser import DocumentParser
from app.business.bid_parsing.device_parameter_document import (
    DeviceParameterContentSegment,
    DeviceParameterContentSegmenter,
    DeviceParameterTitleMarker,
    DeviceParameterTitleExtractor,
)
from app.business.bid_parsing.tender_device_library import (
    TenderCandidateLine,
    TenderTableCell,
    TenderTableGrid,
    TenderTableGridParser,
)
from app.domain.bid_document import BidDocument, BidDocumentType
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
from app.domain.document_ir import DocumentBlockType, DocumentIR
from app.shared.constants import (
    DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
    DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
)
from app.shared.exceptions import PersistenceError


REVIEW_MULTIPLE_DEVICES_IN_TITLE = "MULTIPLE_DEVICES_IN_TITLE"
@dataclass(slots=True)
class _DeviceAggregate:
    """同一规范化设备名的多个标题区间聚合结果。"""

    name: str
    first_order: int
    source_refs: list[TenderSourceReference] = field(default_factory=list)
    facts: list[tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]] = field(
        default_factory=list
    )
    complete: bool = True


@dataclass(frozen=True, slots=True)
class _AppendResult:
    fact_count: int
    contract_rejected: bool = False
    table_invalid: bool = False
    output_truncated: bool = False


class RunDeviceParameterLibraryExtractionHandler:
    """按 TITLE 设备边界解析设备参数文件，并复用招标设备事实契约。"""

    def __init__(
        self,
        *,
        document_repository: BidDocumentRepository,
        library_repository: BidDeviceLibraryRepository,
        parser: DocumentParser,
        artifact_reader: BidDocumentArtifactReader,
        llm: BidDeviceLibraryLLM,
        prompt_batch_characters: int = DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
        fact_batch_max_fields: int = DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
    ) -> None:
        if prompt_batch_characters <= 0:
            raise ValueError("prompt batch character limit must be positive")
        if fact_batch_max_fields <= 0:
            raise ValueError("fact batch field limit must be positive")
        self._document_repository = document_repository
        self._library_repository = library_repository
        self._parser = parser
        self._artifact_reader = artifact_reader
        self._llm = llm
        self._prompt_batch_characters = prompt_batch_characters
        self._fact_batch_max_fields = fact_batch_max_fields

    async def execute(
        self,
        extraction_id: UUID,
        *,
        worker_id: str,
        generation: int,
    ) -> BidDeviceLibraryExtraction:
        extraction = await self._library_repository.get_by_id(extraction_id)
        if extraction is None:
            raise BidDeviceLibraryNotFoundError(
                "device parameter library extraction does not exist"
            )
        document = await self._document_repository.get_by_id(extraction.document_id)
        if document is None:
            raise BidDeviceLibraryNotFoundError(
                "device parameter document does not exist"
            )
        if document.document_type is not BidDocumentType.DEVICE_PARAMETER_DOCUMENT:
            raise ValueError(
                "device parameter extraction requires a DEVICE_PARAMETER_DOCUMENT"
            )

        document_ir = await self._load_or_parse(
            extraction,
            document,
            worker_id=worker_id,
            generation=generation,
        )
        candidates = DeviceParameterTitleExtractor().extract(document_ir)
        if not candidates:
            return await self._finalize_review(
                extraction,
                worker_id,
                generation,
                (REVIEW_NO_DEVICE,),
                (),
            )

        try:
            identifications = await self._identify_titles(candidates)
            markers = tuple(
                DeviceParameterTitleMarker(candidate, result.device_names)
                for candidate, result in zip(candidates, identifications)
            )
            segments = DeviceParameterContentSegmenter().segment(
                document_ir,
                markers,
            )
            aggregates, issues = await self._extract_segments(segments)
        except (BidDeviceLibraryExecutionError, PersistenceError):
            raise
        except Exception as error:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.LLM,
                "LLM_EXTRACTION_FAILED",
            ) from error

        if any(len(marker.device_names) > 1 for marker in markers):
            issues.append(REVIEW_MULTIPLE_DEVICES_IN_TITLE)
        bundles = self._build_bundles(extraction.id, aggregates)
        if not bundles and REVIEW_NO_DEVICE not in issues:
            issues.append(REVIEW_NO_DEVICE)
        review_issues = tuple(dict.fromkeys(issues))
        if review_issues:
            return await self._finalize_review(
                extraction,
                worker_id,
                generation,
                review_issues,
                bundles,
            )
        return await self._library_repository.finalize(
            extraction.id,
            worker_id,
            generation,
            status=BidDeviceLibraryStatus.COMPLETED,
            extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
            model_name=self._llm.model_name,
            vision_model_name=None,
            prompt_versions=DEVICE_PARAMETER_PROMPT_VERSIONS,
            review_issues=(),
            devices=bundles,
        )

    async def _load_or_parse(
        self,
        extraction: BidDeviceLibraryExtraction,
        document: BidDocument,
        *,
        worker_id: str,
        generation: int,
    ) -> DocumentIR:
        if extraction.document_ir_object_key is not None:
            try:
                return await self._artifact_reader.load_document_ir(
                    extraction.document_ir_object_key
                )
            except Exception as error:
                raise BidDeviceLibraryExecutionError(
                    BidDeviceLibraryFailureStage.ARTIFACT,
                    "DOCUMENT_IR_LOAD_FAILED",
                ) from error
        try:
            artifacts = await self._parser.parse(document)
        except Exception as error:
            raise BidDeviceLibraryExecutionError(
                BidDeviceLibraryFailureStage.PARSER,
                type(error).__name__,
            ) from error
        await self._library_repository.save_parse_artifacts(
            extraction.id,
            worker_id,
            generation,
            artifacts,
        )
        await self._document_repository.update_page_count(
            extraction.document_id,
            artifacts.document_ir.page_count,
        )
        return artifacts.document_ir

    async def _identify_titles(
        self,
        candidates: tuple[TenderCandidateLine, ...],
    ) -> tuple[DeviceLineResult, ...]:
        results: list[DeviceLineResult] = []
        for batch in self._prompt_batches(
            candidates,
            DEVICE_PARAMETER_TITLE_SYSTEM_PROMPT,
            build_device_parameter_title_prompt,
        ):
            output: DeviceLineIdentificationOutput = (
                await self._llm.identify_device_parameter_titles(batch)
            )
            by_id = {item.line_id: item for item in output.lines}
            results.extend(by_id[item.line_id] for item in batch)
        return tuple(results)

    async def _extract_segments(
        self,
        segments: tuple[DeviceParameterContentSegment, ...],
    ) -> tuple[dict[str, _DeviceAggregate], list[str]]:
        aggregates: dict[str, _DeviceAggregate] = {}
        issues: list[str] = []
        for segment in segments:
            key = normalize_device_name(segment.device_name)
            aggregate = aggregates.setdefault(
                key,
                _DeviceAggregate(
                    name=segment.device_name,
                    first_order=segment.title.order,
                ),
            )
            aggregate.source_refs.append(segment.title.source_ref)
            append_result = await self._append_segment_facts(aggregate, segment)
            if append_result.contract_rejected:
                aggregate.complete = False
                issues.append(REVIEW_FACT_SOURCE_CONTRACT)
            if append_result.table_invalid:
                aggregate.complete = False
                issues.append(REVIEW_TABLE_INVALID)
            if append_result.output_truncated:
                aggregate.complete = False
                issues.append(REVIEW_FACT_OUTPUT_TRUNCATED)
            if append_result.fact_count == 0:
                aggregate.complete = False
                issues.append(REVIEW_NO_FACTS)
        return aggregates, issues

    async def _append_segment_facts(
        self,
        aggregate: _DeviceAggregate,
        segment: DeviceParameterContentSegment,
    ) -> _AppendResult:
        text_sources: list[BidDevicePromptSource] = []
        fact_count = 0
        contract_rejected = False
        table_invalid = False
        output_truncated = False

        async def flush_text() -> None:
            nonlocal fact_count, contract_rejected, output_truncated
            if not text_sources:
                return
            sources = tuple(text_sources)
            text_sources.clear()
            pending_batches = list(
                self._prompt_batches(
                    sources,
                    FACT_SYSTEM_PROMPT,
                    lambda items: build_fact_prompt(segment.device_name, items),
                    max_items=self._fact_batch_max_fields,
                )
            )
            batch_index = 0
            while batch_index < len(pending_batches):
                batch = pending_batches[batch_index]
                batch_index += 1
                try:
                    output = await self._llm.extract_segment_facts(
                        segment.device_name,
                        batch,
                    )
                except BidDeviceLLMOutputTruncatedError:
                    # 输出长度无法在发送前可靠预估。只按完整来源行二分；单行仍截断
                    # 时停止细分并转人工复核，禁止拆原文或消费残缺 JSON。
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
                    contract_rejected = True
                    continue
                source_map = {item.source_id: item for item in batch}
                facts = self._without_device_name_only(
                    segment.device_name,
                    output.facts,
                )
                aggregate.facts.extend((fact, source_map) for fact in facts)
                fact_count += len(facts)

        for located in segment.blocks:
            block = located.block
            if block.type is DocumentBlockType.TABLE:
                await flush_text()
                try:
                    grid = self._with_physical_page(
                        TenderTableGridParser().parse(block),
                        located.physical_page_number,
                    )
                except ValueError:
                    table_invalid = True
                    continue
                pending_batches = list(
                    self._table_batches(grid, segment.device_name)
                )
                batch_index = 0
                while batch_index < len(pending_batches):
                    batch = pending_batches[batch_index]
                    batch_index += 1
                    try:
                        output = await self._llm.extract_table_facts(
                            segment.device_name,
                            batch,
                        )
                    except BidDeviceLLMOutputTruncatedError:
                        smaller_batches = self._split_truncated_table_batch(batch)
                        if not smaller_batches:
                            output_truncated = True
                            continue
                        pending_batches[batch_index:batch_index] = smaller_batches
                        continue
                    except ValueError:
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
                    facts = self._without_device_name_only(
                        segment.device_name,
                        output.facts,
                    )
                    aggregate.facts.extend((fact, source_map) for fact in facts)
                    fact_count += len(facts)
                continue
            if block.type in {
                DocumentBlockType.PAGE_NUMBER,
                DocumentBlockType.IMAGE,
                DocumentBlockType.INDEX,
            }:
                continue
            for line_index, line in enumerate(block.text.splitlines()):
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
        return _AppendResult(
            fact_count=fact_count,
            contract_rejected=contract_rejected,
            table_invalid=table_invalid,
            output_truncated=output_truncated,
        )

    def _prompt_batches(
        self,
        items,
        system_prompt,
        build_user_prompt,
        *,
        max_items: int | None = None,
    ):
        """按完整来源单位与完整序列化字符数双阈值生成有序批次。"""
        batches = []
        current = []
        for item in items:
            proposed = tuple((*current, item))
            size = serialized_prompt_character_count(
                system_prompt,
                build_user_prompt(proposed),
            )
            if not current and size > self._prompt_batch_characters:
                raise ValueError("single device parameter prompt item exceeds limit")
            item_limit_reached = (
                max_items is not None and len(current) >= max_items
            )
            if current and (
                item_limit_reached or size > self._prompt_batch_characters
            ):
                batches.append(tuple(current))
                current = [item]
                single_size = serialized_prompt_character_count(
                    system_prompt,
                    build_user_prompt(tuple(current)),
                )
                if single_size > self._prompt_batch_characters:
                    raise ValueError(
                        "single device parameter prompt item exceeds limit"
                    )
            else:
                current.append(item)
        if current:
            batches.append(tuple(current))
        return tuple(batches)

    def _table_batches(
        self,
        grid: TenderTableGrid,
        device_name: str,
    ) -> tuple[TenderTableGrid, ...]:
        if not grid.rows:
            raise ValueError("table grid must not be empty")
        if len(grid.rows) == 1:
            if serialized_prompt_character_count(
                TABLE_FACT_SYSTEM_PROMPT,
                build_table_fact_prompt(device_name, grid),
            ) > self._prompt_batch_characters:
                raise ValueError("single device parameter table row exceeds limit")
            return (grid,)
        header = grid.rows[0]
        batches: list[TenderTableGrid] = []
        current_rows: list[tuple[TenderTableCell, ...]] = []
        for row in grid.rows[1:]:
            proposed = TenderTableGrid(
                block_id=grid.block_id,
                rows=(header, *current_rows, row),
            )
            size = serialized_prompt_character_count(
                TABLE_FACT_SYSTEM_PROMPT,
                build_table_fact_prompt(device_name, proposed),
            )
            field_limit_reached = (
                len(current_rows) >= self._fact_batch_max_fields
            )
            if current_rows and (
                field_limit_reached or size > self._prompt_batch_characters
            ):
                batches.append(
                    TenderTableGrid(
                        block_id=grid.block_id,
                        rows=(header, *current_rows),
                    )
                )
                current_rows = [row]
            else:
                current_rows.append(row)
            single = TenderTableGrid(
                block_id=grid.block_id,
                rows=(header, *current_rows),
            )
            if serialized_prompt_character_count(
                TABLE_FACT_SYSTEM_PROMPT,
                build_table_fact_prompt(device_name, single),
            ) > self._prompt_batch_characters:
                raise ValueError("single device parameter table row exceeds limit")
        if current_rows:
            batches.append(
                TenderTableGrid(
                    block_id=grid.block_id,
                    rows=(header, *current_rows),
                )
            )
        return tuple(batches)

    @staticmethod
    def _split_truncated_table_batch(
        grid: TenderTableGrid,
    ) -> tuple[TenderTableGrid, TenderTableGrid] | tuple[()]:
        """按完整逻辑数据行二分，并在两批中重复同一原始表头。"""
        if len(grid.rows) <= 1:
            return ()
        header = grid.rows[0]
        data_rows = grid.rows[1:]
        if len(data_rows) < 2:
            return ()
        split_index = len(data_rows) // 2
        return (
            TenderTableGrid(
                block_id=grid.block_id,
                rows=(header, *data_rows[:split_index]),
            ),
            TenderTableGrid(
                block_id=grid.block_id,
                rows=(header, *data_rows[split_index:]),
            ),
        )

    @staticmethod
    def _with_physical_page(
        grid: TenderTableGrid,
        physical_page_number: int | None,
    ) -> TenderTableGrid:
        return TenderTableGrid(
            block_id=grid.block_id,
            rows=tuple(
                tuple(
                    replace(
                        cell,
                        source_ref=cell.source_ref.model_copy(
                            update={
                                "physical_page_number": physical_page_number
                            }
                        ),
                    )
                    for cell in row
                )
                for row in grid.rows
            ),
        )

    def _build_bundles(
        self,
        extraction_id: UUID,
        aggregates: dict[str, _DeviceAggregate],
    ) -> tuple[TenderDeviceBundle, ...]:
        result: list[TenderDeviceBundle] = []
        valid = sorted(
            (
                aggregate
                for aggregate in aggregates.values()
                if aggregate.complete and aggregate.facts
            ),
            key=lambda aggregate: aggregate.first_order,
        )
        for sequence_no, aggregate in enumerate(valid, start=1):
            device_id = uuid4()
            facts: list[TenderDeviceFact] = []
            deduplicated_facts = self._deduplicate_facts(aggregate.facts)
            for fact_sequence, (fact, sources) in enumerate(
                deduplicated_facts,
                start=1,
            ):
                facts.append(
                    TenderDeviceFact(
                        id=uuid4(),
                        device_id=device_id,
                        sequence_no=fact_sequence,
                        kind=fact.kind,
                        key_text=fact.key_text,
                        value_text=fact.value_text,
                        statement_text=fact.statement_text,
                        fact_status=BidDeviceFactStatus.CONFIRMED,
                        extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
                        source_refs=tuple(
                            sources[source_id].source_ref
                            for source_id in fact.source_ids
                        ),
                    )
                )
            self._mark_conflicts(facts)
            result.append(
                TenderDeviceBundle(
                    device=TenderDevice(
                        id=device_id,
                        extraction_id=extraction_id,
                        name=aggregate.name,
                        sequence_no=sequence_no,
                        source_refs=tuple(
                            self._deduplicate_refs(aggregate.source_refs)
                        ),
                        fact_count=len(facts),
                    ),
                    facts=tuple(facts),
                )
            )
        return tuple(result)

    @staticmethod
    def _deduplicate_facts(
        facts: list[
            tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]
        ],
    ) -> list[tuple[AtomicFactOutput, dict[str, BidDevicePromptSource]]]:
        """仅删除事实文本和完整来源 ID 均相同的重复项，保持首次出现顺序。"""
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
    def _mark_conflicts(facts: list[TenderDeviceFact]) -> None:
        values: dict[str, set[str]] = {}
        for fact in facts:
            if fact.kind is not BidDeviceFactKind.KEY_VALUE:
                continue
            key = unicodedata.normalize("NFKC", fact.key_text or "").casefold()
            value = unicodedata.normalize("NFKC", fact.value_text or "").casefold()
            values.setdefault(key, set()).add(value)
        for index, fact in enumerate(facts):
            if fact.kind is not BidDeviceFactKind.KEY_VALUE:
                continue
            key = unicodedata.normalize("NFKC", fact.key_text or "").casefold()
            if len(values.get(key, ())) > 1:
                facts[index] = fact.model_copy(
                    update={"fact_status": BidDeviceFactStatus.CONFLICT}
                )

    @staticmethod
    def _deduplicate_refs(
        refs: list[TenderSourceReference],
    ) -> list[TenderSourceReference]:
        result: list[TenderSourceReference] = []
        seen: set[tuple[object, ...]] = set()
        for ref in refs:
            key = (
                ref.block_id,
                ref.source_pointer,
                ref.physical_page_number,
                ref.line_index,
                ref.table_row,
                ref.table_column,
            )
            if key not in seen:
                seen.add(key)
                result.append(ref)
        return result

    async def _finalize_review(
        self,
        extraction: BidDeviceLibraryExtraction,
        worker_id: str,
        generation: int,
        issues: tuple[str, ...],
        devices: tuple[TenderDeviceBundle, ...],
    ) -> BidDeviceLibraryExtraction:
        return await self._library_repository.require_human_review(
            extraction.id,
            worker_id,
            generation,
            extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
            model_name=self._llm.model_name,
            vision_model_name=None,
            prompt_versions=DEVICE_PARAMETER_PROMPT_VERSIONS,
            review_issues=issues,
            devices=devices,
        )
