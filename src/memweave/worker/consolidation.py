"""Claim resumed jobs and atomically apply their memory decisions."""

import asyncio
import json
import logging
from itertools import groupby

from memweave.core.budget import TokenCounter
from memweave.core.compactor import Compactor
from memweave.core.consolidator import PreparedDecisions, decide_batch, prepare_group_decisions, resolve_prepared_job
from memweave.core.dossiers import DEFAULT_MAX_ENTITIES, DEFAULT_MIN_MEMORIES, DossierRefreshReport, EntityDossierSynthesizer
from memweave.core.entities import merge_entity_mentions
from memweave.core.extractor import (
    UsageLedger, build_answering_question, estimate_extract_input_tokens, extract_batch,
)
from memweave.core.memory import MemoryService
from memweave.core.scenes import (
    DEFAULT_MAX_TOPICS,
    DEFAULT_MIN_SESSION_TURNS,
    DEFAULT_MIN_TOPIC_SESSIONS,
    SceneRefreshReport,
    SessionSceneSynthesizer,
)
from memweave.core.write_policy import is_chitchat_turn, is_question_only_turn
from memweave.llm import ConsolidationModel
from memweave.profiles import Profile, ProfileCatalog, existing_slot_keys
from memweave.schemas import Candidate, ConsolidationJob, Memory, MemoryWriteResult, Scope, TargetKind, TokenUsage, Turn

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
EXTRACT_INPUT_SOFT_LIMIT = 9500


class ConsolidationWorker:
    def __init__(
        self, memory: MemoryService, model: ConsolidationModel, compactor: Compactor,
        *, automatic: bool, batch_size: int, idle_seconds: float, profiles: ProfileCatalog | None = None,
        lease_poll_seconds: float = 5.0,
    ):
        self.memory, self.repo, self.model = memory, memory.repo, model
        self.enable_temporal_index = getattr(memory, "enable_temporal_index", False)
        self.enable_entity_dossiers = getattr(memory, "enable_entity_dossiers", False)
        self.enable_session_scenes = getattr(memory, "enable_session_scenes", False)
        self.compactor = compactor
        self.profiles = profiles or ProfileCatalog()
        self.extract_count = TokenCounter(calibrated=True)
        self.dossiers = EntityDossierSynthesizer(self.repo, self.model, self.extract_count)
        self.scenes = SessionSceneSynthesizer(self.repo, self.model, self.extract_count)
        self.automatic, self.batch_size, self.idle_seconds = automatic, batch_size, idle_seconds
        self.wake = asyncio.Event()
        self.drain_lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.last_activity = float("-inf")

        self._distributed = hasattr(self.repo, "try_acquire_worker_lease")
        if lease_poll_seconds <= 0:
            raise ValueError("Worker lease polling interval must be positive")
        self._lease_poll = lease_poll_seconds
        self._leadership = None

    async def _elect(self) -> bool:
        def acquire():
            if not self.repo.try_acquire_worker_lease():
                return None
            generation = getattr(self.repo, "worker_lease_generation", 0)
            if generation != self._leadership:
                self.repo.recover_jobs()
            return generation

        # Cancellation cannot stop a worker thread. Join it before releasing the
        # session or it could acquire a lease after shutdown.
        pending = asyncio.create_task(asyncio.to_thread(acquire))
        try:
            self._leadership = await asyncio.shield(pending)
        except asyncio.CancelledError:
            await asyncio.gather(pending, return_exceptions=True)
            raise
        return self._leadership is not None

    async def start(self) -> None:
        if self._distributed:
            try:
                await self._elect()
            except BaseException:
                await asyncio.to_thread(self.repo.release_worker_lease)
                raise
        else:
            await asyncio.to_thread(self.repo.recover_jobs)
        if self.automatic:
            self.task = asyncio.create_task(self._run(), name="memweave-outbox")
            self.wake.set()

    async def stop(self) -> None:
        try:
            if self.task is not None:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
        finally:
            if self._distributed:
                self._leadership = None
                await asyncio.to_thread(self.repo.release_worker_lease)

    def notify(self) -> None:
        if self.automatic:
            self.last_activity = asyncio.get_running_loop().time()
            self.wake.set()

    async def _run(self) -> None:
        recover_summaries = True
        while True:
            try:
                if self._distributed:
                    # Notifications are process-local. Poll even while leader to
                    # pick up jobs submitted via other replicas.
                    if self._leadership is None:
                        await asyncio.sleep(self._lease_poll)
                    else:
                        try:
                            await asyncio.wait_for(self.wake.wait(), timeout=self._lease_poll)
                        except TimeoutError:
                            pass
                    previous = self._leadership
                    if not await self._elect():
                        continue
                    recover_summaries |= previous != self._leadership
                else:
                    await self.wake.wait()
                self.wake.clear()
                await self.drain(min_size=self.batch_size)
                delay = self.idle_seconds - (asyncio.get_running_loop().time() - self.last_activity)
                if delay > 0:
                    try:
                        await asyncio.wait_for(self.wake.wait(), timeout=delay)
                        continue
                    except TimeoutError:
                        pass
                await self.drain()
                if self._distributed and self._leadership is None:
                    continue
                if recover_summaries:
                    for scope in await asyncio.to_thread(self.repo.list_summary_scopes):
                        await self._compact(scope)
                    recover_summaries = False
            except Exception:
                logger.exception("Consolidation queue paused after a storage error")
                await asyncio.sleep(1)
                self.wake.set()

    async def status(self) -> dict:
        counts, usage, summary_usage = await asyncio.gather(
            asyncio.to_thread(self.repo.job_counts),
            asyncio.to_thread(self.repo.job_usage),
            asyncio.to_thread(self.repo.summary_usage),
        )
        return {**counts, "usage": usage, "summary_usage": summary_usage, "total_usage": usage + summary_usage}

    async def drain(
        self, *, min_size: int = 1, scope: Scope | None = None, profile: Profile | None = None, compact: bool = True,
        trace: list[dict] | None = None, cross_session: bool = False,
    ) -> dict:
        """Drain the queue. An explicit trace list receives the protected diagnostic transcript."""
        async with self.drain_lock:
            processed = set()
            batches = 0
            scopes = {}
            dossier_scopes = {}
            while True:
                if self._distributed and asyncio.current_task() is self.task and not await self._elect():
                    break
                jobs = await asyncio.to_thread(
                    self.repo.claim_batch, self.batch_size, min_size=min_size, scope=scope, cross_session=cross_session,
                )
                if not jobs:
                    break
                batch_scope = self._scope(jobs[0])
                if compact:
                    for job in jobs:
                        job_scope = self._scope(job)
                        scopes[tuple(job_scope.model_dump().values())] = job_scope
                if self.enable_entity_dossiers or self.enable_session_scenes:
                    task_key = (batch_scope.tenant_id, batch_scope.user_id, batch_scope.project_id, batch_scope.task_id)
                    dossier_scopes[task_key] = batch_scope
                for profile_id, grouped in groupby(jobs, key=lambda job: job.profile_id or (profile or self.profiles.default).id):
                    batches += 1
                    group = list(grouped)
                    semantic_labels = await self._extract_group(batch_scope, group, profile_id, trace=trace)
                    turns_indexed = False
                    try:
                        await self.memory.index_turns(batch_scope, [
                            turn for job in group for turn in (job.source_turn, job.assistant_turn)
                        ])
                        turns_indexed = True
                    except Exception:
                        logger.warning("Derived turn index update failed; authoritative transcript was committed", exc_info=True)
                    if getattr(self.memory, "enable_episode_index", False):
                        try:
                            await self.memory.refresh_episode_index(batch_scope, embed=turns_indexed)
                        except Exception:
                            logger.warning("Derived episode index update failed; authoritative transcript was committed",
                                           exc_info=True)
                    await asyncio.to_thread(self._index_turn_entities, group, semantic_labels)
                processed.update(job.job_id for job in jobs)

            for batch_scope in scopes.values():
                await self._compact(batch_scope)
            for batch_scope in dossier_scopes.values():
                if self.enable_entity_dossiers:
                    await self._refresh_dossiers(batch_scope)
                if compact and self.enable_session_scenes:
                    await self._refresh_scenes(batch_scope)
            return {**(await self.status()), "processed": len(processed), "batches": batches}

    async def refresh_session_scenes(
        self, scope: Scope, *, min_turns: int = DEFAULT_MIN_SESSION_TURNS, concurrency: int = 4,
        embed: bool = True, batch_sessions: int = 1, include_topics: bool = True,
    ) -> SceneRefreshReport:
        report = await self.scenes.refresh_dirty(
            scope, min_turns=min_turns, concurrency=concurrency, batch_sessions=batch_sessions,
        )
        if include_topics:
            try:
                topic_report = await self.scenes.refresh_topic_clusters(scope)
                report.refreshed.extend(topic_report.refreshed)
                report.skipped.extend(topic_report.skipped)
                report.failed.extend(topic_report.failed)
                report.usage += topic_report.usage
                report.tokens_by_session.update(topic_report.tokens_by_session)
            except Exception:
                logger.warning("Cross-session topic scene synthesis failed; single-session scenes were committed", exc_info=True)
        if embed:
            try:
                if report.refreshed:
                    await self.memory.index_session_scenes(scope, report.refreshed, force=True)
                await self.memory.index_session_scenes(scope, None, force=False)
            except Exception:
                logger.warning("Derived session scene vector update failed; authoritative scenes were committed", exc_info=True)
        return report

    async def refresh_topic_scenes(
        self, scope: Scope, *, min_sessions: int = DEFAULT_MIN_TOPIC_SESSIONS,
        max_topics: int = DEFAULT_MAX_TOPICS, force: bool = False, embed: bool = True,
    ) -> SceneRefreshReport:
        """Incrementally synthesize or refresh cross-session topic MemScenes from clean single-session scenes."""
        report = await self.scenes.refresh_topic_clusters(
            scope, min_sessions=min_sessions, max_topics=max_topics, force=force,
        )
        if embed:
            try:
                if report.refreshed:
                    await self.memory.index_session_scenes(scope, report.refreshed, force=True)
                await self.memory.index_session_scenes(scope, None, force=False)
            except Exception:
                logger.warning("Derived topic scene vector update failed; authoritative topic scenes were committed", exc_info=True)
        return report

    async def _refresh_scenes(self, scope: Scope) -> None:
        try:
            await self.refresh_session_scenes(scope)
        except Exception:
            logger.exception("Session scene refresh failed; authoritative memories were committed")

    async def refresh_entity_dossiers(
        self, scope: Scope, *, min_memories: int = DEFAULT_MIN_MEMORIES, max_entities: int = DEFAULT_MAX_ENTITIES,
        force: bool = False,
    ) -> DossierRefreshReport:
        """Incrementally build or refresh dirty entity dossiers without rebuilding turns or memories."""
        return await self.dossiers.refresh_scope(
            scope, min_memories=min_memories, max_entities=max_entities, force=force,
        )

    async def _refresh_dossiers(self, scope: Scope) -> None:
        try:
            await self.refresh_entity_dossiers(scope)
        except Exception:
            logger.warning("Derived entity dossier refresh failed; authoritative data was committed", exc_info=True)

    async def _extract_group(
        self, scope: Scope, jobs: list[ConsolidationJob], profile_id: str, *, trace: list[dict] | None,
    ) -> dict[int, list[str]]:
        ledger = UsageLedger(self.model, trace=trace)
        informative = []
        for job in jobs:
            if is_chitchat_turn(job.source_turn.content):
                ledger.record("extract_skipped", source_turn_id=job.source_turn.turn_id, source_turn_seq=job.source_turn_seq,
                              reason="chitchat")
                await self._process(job, [], trace=trace)
            elif len(jobs) > 1 and is_question_only_turn(job.source_turn.content):
                ledger.record("extract_skipped", source_turn_id=job.source_turn.turn_id, source_turn_seq=job.source_turn_seq,
                              reason="question_only")
                await self._process(job, [], trace=trace)
            else:
                informative.append(job)
        if not informative:
            return {}

        try:
            profile = self.profiles.resolve(profile_id)
            active_slots, recent_slots = await self._active_slot_hints(scope)
            answering_questions = await self._answering_questions(scope, informative)
        except Exception as exc:
            await self._fail_extraction(informative, exc, ledger)
            return {}
        options = dict(profile=profile, active_slots=active_slots, recent_slots=recent_slots,
                       include_temporal=self.enable_temporal_index, answering_questions=answering_questions)
        candidates = {}
        extracted = []
        bisected_recorded: set[str] = set()
        pending_chunks = list(self._extract_chunks(informative, options))
        while pending_chunks:
            chunk = pending_chunks.pop(0)
            ledger = UsageLedger(self.model, trace=trace)
            try:
                rows = await extract_batch(chunk, ledger, **options)
            except json.JSONDecodeError as exc:
                if len(chunk) > 1:
                    mid = len(chunk) // 2
                    logger.warning(
                        "Extract batch JSON decode failed for %d jobs; bisecting into %d + %d",
                        len(chunk), mid, len(chunk) - mid,
                    )
                    if ledger.usage.total_tokens and chunk[0].job_id not in bisected_recorded:
                        if await asyncio.to_thread(
                            self.repo.record_job_usage, chunk[0].job_id, chunk[0].attempts, ledger.usage,
                        ):
                            bisected_recorded.add(chunk[0].job_id)
                    pending_chunks[0:0] = [chunk[:mid], chunk[mid:]]
                    continue
                await self._fail_extraction(chunk, exc, ledger)
                continue
            except Exception as exc:
                await self._fail_extraction(chunk, exc, ledger)
                continue
            first = chunk[0]
            if first.job_id in bisected_recorded or await asyncio.to_thread(
                self.repo.record_job_usage, first.job_id, first.attempts, ledger.usage,
            ):
                candidates.update(rows)
                extracted.extend(chunk)
            else:
                ledger.record("extract_skipped", source_turn_id=first.source_turn.turn_id, source_turn_seq=first.source_turn_seq,
                              reason="job_usage_not_recorded")
        return await self._process_group(extracted, candidates, trace=trace)

    async def _answering_questions(self, scope: Scope, jobs: list[ConsolidationJob]) -> dict[str, str]:
        reader = getattr(self.repo, "get_adjacent_turns", None)
        if reader is None or not jobs:
            return {}
        turn_ids = [job.source_turn.turn_id for job in jobs]
        adjacent = await asyncio.to_thread(reader, scope, turn_ids, window_before=3, window_after=0)
        questions = {}
        for turn_id in turn_ids:
            if question := build_answering_question(adjacent.get(turn_id, ())):
                questions[turn_id] = question
        return questions

    async def _active_slot_hints(self, scope: Scope) -> tuple[dict[str, list[str]], list[tuple[str, str]]]:
        blocks, active = await asyncio.gather(
            asyncio.to_thread(self.repo.get_core_blocks, scope), asyncio.to_thread(self.repo.list_memories, scope),
        )
        slots = {kind: set(keys) for kind, keys in existing_slot_keys(blocks).items()}
        recent = list(dict.fromkeys((item.memory_type, item.slot_key) for item in reversed(active) if item.slot_key))
        for kind, slot in recent:
            slots.setdefault(kind, set()).add(slot)
        return {kind: sorted(keys) for kind, keys in slots.items()}, recent

    def _extract_chunks(self, jobs: list[ConsolidationJob], options: dict):
        chunk = []
        for job in jobs:
            if chunk and estimate_extract_input_tokens([*chunk, job], self.extract_count, **options) > EXTRACT_INPUT_SOFT_LIMIT:
                yield chunk
                chunk = []
            chunk.append(job)
        if chunk:
            yield chunk

    async def _fail_extraction(self, jobs: list[ConsolidationJob], exc: Exception, ledger: UsageLedger) -> None:
        for index, job in enumerate(jobs):
            ledger.record("job_error", source_turn_id=job.source_turn.turn_id, source_turn_seq=job.source_turn_seq,
                          step="extract", error_type=type(exc).__name__)
            await self._failure(job, exc, ledger.usage if index == 0 else TokenUsage())

    async def _process_group(
        self, jobs: list[ConsolidationJob], candidates_by_seq: dict[int, list[Candidate]], *, trace: list[dict] | None,
    ) -> dict[int, list[str]]:
        if not jobs:
            return {}
        ordered = sorted(jobs, key=lambda job: job.source_turn_seq)
        ledger = UsageLedger(self.model, trace=trace)
        prepared = {}
        if len(ordered) > 1:
            try:
                prepared = await prepare_group_decisions(self.memory, self._scope(ordered[0]), candidates_by_seq, ledger)
            except Exception as exc:
                ledger.record("group_decision_fallback", error_type=type(exc).__name__)
                logger.warning("Group decision planning failed (%s); retrying by job", type(exc).__name__)
        committed_types = set()
        labels = {}
        for index, job in enumerate(ordered):
            seq = job.source_turn_seq
            labels[seq] = await self._process(
                job, candidates_by_seq[seq], trace=trace, prepared=prepared.get(seq),
                committed_types=committed_types, shared_usage=ledger.usage if index == 0 else None,
            )
        return labels

    def _index_turn_entities(self, jobs: list[ConsolidationJob], semantic_labels: dict[int, list[str]]) -> None:
        for job in jobs:
            scope = self._scope(job)
            source, reply = job.source_turn, job.assistant_turn
            self._link_entities(scope, "turn", source.turn_id, source.turn_seq, source.content,
                                semantic_labels.get(source.turn_seq, ()))
            self._link_entities(scope, "turn", reply.turn_id, reply.turn_seq, reply.content)
            if self.enable_temporal_index:
                self._link_temporal(scope, source)
                self._link_temporal(scope, reply)

    def _index_committed_entities(
        self, scope: Scope, candidates: list[Candidate], results: list[MemoryWriteResult],
        source: Turn | None = None,
    ) -> list[str]:
        source_labels = []
        for candidate, result in zip(candidates, results):
            memory = result.memory
            if memory is None or result.audit.action not in {"ADD", "UPDATE", "MERGE"}:
                continue
            if memory.source_turn_seq != candidate.source_turn_seq:
                continue
            source_labels.extend(candidate.entities)
            self._link_entities(scope, "memory", memory.memory_id, memory.source_turn_seq, memory.content,
                                candidate.entities)
            if self.enable_temporal_index:
                self._link_temporal(scope, memory, source=source,
                                    explicit_occurred=(candidate.occurred_at, candidate.occurred_end),
                                    content=candidate.content if result.audit.action == "MERGE" else None)
        return source_labels

    def _link_entities(self, scope: Scope, kind: TargetKind, target_id: str, seq: int, content: str,
                       labels=()) -> None:
        try:
            if entities := merge_entity_mentions(content, labels):
                self.repo.upsert_entity_links(scope, kind, target_id, seq, entities)
                if kind == "memory" and labels:
                    self.repo.mark_entity_dossiers_dirty(scope, [entity.norm_key for entity in entities])
        except Exception:
            logger.warning("Derived entity index update failed for %s; authoritative data was committed",
                           kind, exc_info=True)

    def _link_temporal(self, scope: Scope, target: Turn | Memory, **options) -> None:
        try:
            self.memory.index_temporal_target(scope, target, **options)
        except Exception:
            logger.warning("Derived temporal index update failed; authoritative data was committed", exc_info=True)

    async def _compact(self, scope: Scope) -> None:
        try:
            await self.compactor.compact(scope)
        except Exception:
            logger.exception("Session summary did not advance")

    @staticmethod
    def _scope(job: ConsolidationJob) -> Scope:
        return Scope(**job.source_turn.model_dump(), agent_id=job.agent_id)

    async def _failure(self, job: ConsolidationJob, exc: Exception, usage: TokenUsage) -> None:
        logger.warning("Outbox job %s failed at attempt %d (%s)", job.job_id, job.attempts, type(exc).__name__)
        await asyncio.to_thread(self.repo.fail_job, job.job_id, job.attempts, type(exc).__name__, MAX_ATTEMPTS, usage)

    async def _process(
        self, job: ConsolidationJob, candidates: list[Candidate], *, trace: list[dict] | None,
        prepared: PreparedDecisions | None = None, committed_types: set[tuple[str, str]] | None = None,
        shared_usage: TokenUsage | None = None,
    ) -> list[str]:
        ledger = UsageLedger(self.model, trace=trace)
        if shared_usage is not None:
            ledger.usage = shared_usage
        scope = self._scope(job)
        try:
            if prepared is not None and committed_types is not None:
                decisions = await resolve_prepared_job(self.memory, scope, prepared, ledger, committed_types)
            else:
                decisions = await decide_batch(self.memory, scope, candidates, ledger) if candidates else []
            results = await asyncio.to_thread(self.repo.apply_job, job.job_id, job.attempts, decisions, ledger.usage)
        except Exception as exc:
            ledger.record("job_error", source_turn_id=job.source_turn.turn_id, source_turn_seq=job.source_turn_seq,
                          step="decide_or_apply", error_type=type(exc).__name__)
            await self._failure(job, exc, ledger.usage)
            return []
        if committed_types is not None:
            committed_types.update((item.memory.visibility, item.memory.memory_type) for item in results
                                   if item.memory and item.audit.action in {"ADD", "UPDATE", "MERGE", "DELETE"})
        if trace is not None:
            ledger.record(
                "apply_job", source_turn_id=job.source_turn.turn_id, source_turn_seq=job.source_turn_seq,
                decisions=[item.model_dump(mode="json") for item in decisions],
                results=[{
                    "action": item.audit.action, "reason": item.audit.reason,
                    "memory_id": item.memory.memory_id if item.memory else None,
                    "old_memory_id": item.old_memory.memory_id if item.old_memory else None,
                    "version": item.memory.version if item.memory else None,
                } for item in results],
            )
        await self.memory.sync_results(results)
        return await asyncio.to_thread(self._index_committed_entities, scope, candidates, results, job.source_turn)
