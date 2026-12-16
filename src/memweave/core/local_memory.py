"""SQLite-only memory. The repository maintains its FTS mirrors in the source transaction."""

import asyncio
import logging

from memweave.config import Settings
from memweave.schemas import MemoryWriteResult, Scope, Turn
from memweave.storage.sqlite_store import SQLiteRepository

from .entities import extract_local_entities
from .memory import MemoryService

logger = logging.getLogger(__name__)


class LocalMemory(MemoryService):
    def __init__(self, repo: SQLiteRepository, settings: Settings | None = None):
        config = settings or Settings(mode="local")
        self.dual_granularity = config.dual_granularity
        self.context_budget, self.hook_token_budget = config.context_budget, config.hook_token_budget
        self.planner = self.reflector = self.observer = None
        if config.query_planner:
            from .local_planner import LocalPlanner

            self.planner = LocalPlanner(config.chat)
        if config.reflector_consolidate:
            from .local_reflector import LocalReflector

            self.reflector = LocalReflector(repo, config)
        if config.observer_consolidate or config.observer_v2 or config.observer_compact:
            from .local_observer import LocalObserver

            self.observer = LocalObserver(repo, config)
        self.paired_render = config.mcp_paired_render or self.dual_granularity
        self.evidence_dates = config.evidence_dates and (self.paired_render or config.chrono_order)
        self.query_head_tail = config.query_head_tail
        self.chrono_order = config.chrono_order or self.dual_granularity
        self.evidence_window = config.evidence_window
        self.pair_protect = self.dual_granularity or (config.mcp_pair_protect and self.paired_render)
        self.session_diversity = config.session_diversity
        self.elastic_l3 = config.elastic_l3
        self.session_neighbors = config.session_neighbors
        self.derived_backseed = config.derived_backseed
        self.listwise = None
        if config.local_listwise and config.mode == "local" and config.local_embed:
            from .local_listwise import LocalListwise

            self.listwise = LocalListwise(config.chat, config.listwise_pool, config.listwise_timeout_sec,
                                           dates=config.evidence_dates)
        self.adaptive_hop = None
        if config.adaptive_hop:
            from .local_hop import LocalHop

            self.adaptive_hop = LocalHop(config.chat, v2=config.local_fusion_v2)
        super().__init__(
            repo, vectors=None, embedding=None, reranker=None,
            enable_entity_graph=config.enable_entity_graph,
            enable_temporal_index=config.enable_temporal_index,
            enable_episode_index=config.enable_episode_index,
            enable_entity_dossiers=config.enable_entity_dossiers,
            enable_session_scenes=config.enable_session_scenes,
            enable_event_retrieval=config.enable_event_retrieval,
        )

    async def paired_options(self, scope, raw, preceding, as_of):
        """Collect the missing forward direction, including neighbors outside the two ranked lists."""
        from .source import is_assistant_turn

        links = dict(preceding)
        linked_users = {u.turn_id for u in preceding.values()}
        users = [u.turn_id for u in raw.values()
                 if u.role == "user" and not is_assistant_turn(u) and u.turn_id not in linked_users]
        if users:
            following = await asyncio.to_thread(self.repo.get_adjacent_turns, scope, users,
                                                window_before=0, window_after=1, as_of=as_of)
            for uid, neighbors in following.items():
                if neighbors and is_assistant_turn(neighbors[0]):
                    links[uid] = neighbors[0]
        return links

    async def select_turns(self, scope, query, candidates, raw, baseline, k, trace, *, as_of=None, pairs=None):
        """Reauthorize before any prompt construction. The selector has no storage capability."""
        from .budget import can_cite_source
        from .local_fusion import _conflicts, diverse_anchors, protect_first, split_channels
        from .local_listwise import Option, build_pool
        from .source import is_assistant_turn

        attached = await self.paired_options(scope, raw, pairs, as_of) if pairs is not None else {}
        turns = {t.turn_id: t for t in [*raw.values(), *attached.values()]
                 if can_cite_source(t, scope) and (as_of is None or t.created_at <= as_of)}
        inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, list(turns), as_of=as_of) if turns else set()
        visible = [t for t in turns.values() if t.turn_id not in inactive]
        blocked = _conflicts(query, visible)
        allowed = {t.turn_id: t for t in visible if id(t) not in blocked}
        rows = [x for x in candidates if x.turn_id in allowed]

        both = {}
        for uid, other in attached.items():
            if uid not in allowed or other.turn_id not in allowed:
                continue
            user, reply = sorted((allowed[uid], allowed[other.turn_id]), key=lambda t: t.turn_seq)
            if (user.session_id == reply.session_id and user.turn_seq < reply.turn_seq
                    and user.role == "user" and not is_assistant_turn(user) and is_assistant_turn(reply)):
                both[user.turn_id] = reply
                both[reply.turn_id] = user

        def option(x):
            return Option(x, allowed[x.turn_id], both.get(x.turn_id))

        anchors, _ = split_channels(rows, v2=True)
        anchors.sort(key=lambda x: x.rrf_score or 0, reverse=True)
        protect_first(anchors)
        anchors = diverse_anchors(query, anchors, 2)
        dense = [option(x) for x in rows if x.dense_score is not None]
        by_id = {x.turn_id: x for x in rows}
        backup = [option(by_id[x.turn_id]) for x in baseline if x.turn_id in by_id]
        pool = build_pool([option(x) for x in anchors], dense, self.listwise.pool, baseline=backup)
        selection = await self.listwise.select(query, pool, k, [x.turn_id for x in baseline], trace)
        if selection:
            trace["priority_count"] = getattr(selection, "priority_count", len(selection))
        return selection

    async def sync_results(self, results: list[MemoryWriteResult]) -> None:
        # No vector mirror to synchronize.
        return None

    async def _dense_routes_with_episodes(self, *args, **kwargs):
        return [], [], [], []

    async def _expanded_dense(self, scope, queries, memory_limit, turn_limit):
        return [([], []) for _ in queries]

    async def index_turns(self, scope, turns, *, concurrency=1):
        return {}

    async def _sync_episode_session(self, scope, turns, *, embed):
        return await super()._sync_episode_session(scope, turns, embed=False)

    async def rebuild_vector_index(self) -> int:
        raise RuntimeError("Vector indexing is unavailable in local mode.")

    async def _index_write(
        self, scope: Scope, result: MemoryWriteResult, content: str, *, source: Turn | None = None,
    ) -> None:
        await super()._index_write(scope, result, content, source=source)
        memory = result.memory
        if memory is None or result.audit.action not in {"ADD", "UPDATE", "MERGE"}:
            return

        # There is no consolidation worker in local mode. Maintain deterministic
        # auxiliary indexes only for committed facts and their actual source turns.
        def index_local():
            if source is not None and self.enable_temporal_index:
                self.index_temporal_target(scope, source)
            if self.enable_entity_graph:
                targets = [("memory", memory.memory_id, memory.source_turn_seq, memory.content)]
                if source is not None:
                    targets.append(("turn", source.turn_id, source.turn_seq, source.content))
                for kind, key, seq, text in targets:
                    if entities := extract_local_entities(text):
                        self.repo.upsert_entity_links(scope, kind, key, seq, entities)

        if self.enable_entity_graph or (source is not None and self.enable_temporal_index):
            try:
                await asyncio.to_thread(index_local)
            except Exception:
                logger.warning("Local auxiliary index update failed after SQLite commit", exc_info=True)
