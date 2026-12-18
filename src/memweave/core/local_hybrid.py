"""Opt-in SQLite hybrid routing. No providers, model workers, or Qdrant lifecycle."""
import asyncio
import logging

from memweave.core.budget import can_cite_source
from memweave.core.local_evidence import LITERAL as _LITERAL, hook_query
from memweave.core.local_fusion import LocalFusion, SemanticTail, diverse_anchors, split_channels
from memweave.core.local_memory import LocalMemory
from memweave.local_embed import BGE_MODEL, LocalONNXEmbedding
from memweave.storage.sqlite_store import SQLiteRepository, _load_turn
from memweave.storage.sqlite_vec_store import SQLiteVecStore

logger = logging.getLogger(__name__)
_MIN_COSINE = 0.80


class HybridRepository(SQLiteRepository):
    """The writer loads vec0 on the same connection as the authorized change."""

    def __init__(self, settings):
        self._observer_reads = settings.observer_v2 or settings.observer_compact
        self._observer_ids_first = settings.dual_granularity or settings.mcp_pair_protect
        self.encoder = LocalONNXEmbedding(
            settings.local_embed_model, settings.local_embed_cache_dir,
            offline=settings.local_embed_offline, threads=settings.local_embed_threads,
        )
        super().__init__(settings.sqlite_path)
        self.vector_index = None

    def _configure_read_connection(self, connection):
        super()._configure_read_connection(connection)
        if self._observer_reads:
            # A bounded, connection-local page cache avoids re-reading the same source indexes.
            connection.execute("PRAGMA cache_size = -16384")

    def initialize(self):
        super().initialize()
        self.vector_index = SQLiteVecStore(self.path, self.encoder.dimension, fingerprint=self.encoder.fingerprint)

    def close(self):
        if self.vector_index is not None:
            self.vector_index.close()
        super().close()

    def _persist_change(self, connection, scope, change, created_by, *args, **kwargs):
        result = super()._persist_change(connection, scope, change, created_by, *args, **kwargs)
        if kwargs.get("observed_at") is not None:
            return result  # The window writes both precomputed indexes inside this transaction.
        if result.audit.action in {"ADD", "UPDATE", "MERGE"} and result.memory:
            row = connection.execute("SELECT * FROM turns WHERE turn_id=?", (change.source_turn_id,)).fetchone()
            turn = _load_turn(row)
            texts = list(dict.fromkeys((turn.content, result.memory.content)))
            self.vector_index.write_source(connection, turn, result.memory, self.encoder.encode(texts))
        return result

    def append_user_turn(self, scope, content, token_count):
        from memweave.storage.sqlite_store import _timestamp
        vector = self.encoder.encode([content])[0]
        with self._connection(write=True) as db:
            turn = self._insert_turn(db, scope, "user", content, token_count, _timestamp())
            self.vector_index.write_turn(db, turn, vector)
            return turn


class HybridMemory(LocalMemory):
    def __init__(self, repo: HybridRepository, settings):
        super().__init__(repo, settings)
        self.embedding = repo.encoder
        self.vectors = repo.vector_index
        self.strict = settings.local_embed_strict
        ranker = None
        if settings.local_rerank:
            from memweave.local_rerank import LocalONNXReranker

            ranker = LocalONNXReranker(
                settings.local_rerank_model, settings.local_rerank_cache_dir,
                offline=settings.local_rerank_offline, threads=settings.local_embed_threads,
            )
        bge = settings.local_embed_model == BGE_MODEL
        self.min_cosine = .50 if bge else _MIN_COSINE
        self.fusion = LocalFusion(ranker, bge=bge, v2=settings.local_fusion_v2) if settings.local_calibrated else None
        self.tail_backfill = settings.local_hybrid_tail_backfill
        self.hybrid_status = "ready" if self.vectors.has_turn_vectors() else "lexical_until_indexed"

    def local_fusion(self, query):
        return None if _LITERAL.search(query) else self.fusion

    def semantic_tail(self, query, mode):
        if self.tail_backfill and mode == "current" and query.strip() and self.local_fusion(query):
            return SemanticTail(query)
        return None

    async def _dense_routes_with_episodes(
        self, scope, query, memory_limit, turn_limit, *, episode_limit=0, scene_limit=0, trace=None,
    ):
        if not query.strip() or _LITERAL.search(query):
            return [], [], [], []
        if self.fusion:
            episode_limit = scene_limit = 0

        def nearest():
            requests = (
                (memory_limit, self.vectors.search), (turn_limit, self.vectors.search_turns),
                (episode_limit, self.vectors.search_episodes), (scene_limit, self.vectors.search_scenes),
            )
            return tuple([h for h in search(scope, vector, limit) if self.fusion or h.score >= self.min_cosine] if limit else []
                         for limit, search in requests)

        try:
            if turn_limit and not memory_limit and not await asyncio.to_thread(self.vectors.has_turn_vectors, scope):
                self.hybrid_status = "lexical_until_indexed"
                return [], [], [], []
            vector = await self.embedding.embed_query(query)
            hits = await asyncio.to_thread(nearest)
            self.hybrid_status = "ready"
            return hits
        except Exception:
            self.hybrid_status = "lexical_on_vector_error"
            if self.strict:
                raise
            logger.warning("Local vector search failed. Serving BM25 only.", exc_info=True)
            return [], [], [], []

    async def search_hook_turns(self, scope, args, *, selector_trace=None, semantic_tail=None):
        query = hook_query(args.query, head_tail=self.query_head_tail)
        at = args.as_of if args.query_mode == "as_of" else None
        lexical, dense = await asyncio.gather(
            asyncio.to_thread(self.repo.search_turns_fts, scope, query, 40, query_mode=args.query_mode, as_of=at),
            self._dense_routes_with_episodes(scope, query, 0, 40),
        )
        # Shared scorer reopens authoritative rows and filters stale/hidden IDs before RRF.
        ranked, visible = await self._score_turns(scope, args.query_mode, at, None, set(), lexical, dense[1])
        limit = min(args.limit, 6 if self.dual_granularity and self.hook_token_budget >= 2400 else 4)
        allowed = [x for x in ranked if can_cite_source(visible[x.turn_id], scope)]
        if self.tail_backfill and semantic_tail is not None and args.query_mode == "current" and self.local_fusion(query):
            semantic_tail.collect(allowed)
        if fusion := self.local_fusion(query):
            strong_ids = set()
            anchors, additions = split_channels(allowed, bge=fusion.bge, v2=fusion.v2, strong_ids=strong_ids)
            if fusion.v2:
                anchors.sort(key=lambda x: x.rrf_score or 0, reverse=True)
            chosen = await fusion.select(query, anchors, additions, capacity=limit, pool=8,
                                         strong_ids=strong_ids, per_session=2 if self.session_diversity else None)
        else:
            chosen = sorted(allowed, key=lambda e: e.rrf_score, reverse=True)
            if self.session_diversity:
                for item in chosen:
                    item.session_id = visible[item.turn_id].session_id
                chosen = diverse_anchors(query, chosen, 2)
        result = [visible[e.turn_id] for e in chosen[:limit]]
        if self.listwise and selector_trace is not None:
            selection = await self.select_turns(scope, query, allowed, visible, result, limit, selector_trace, as_of=at)
            if selection:
                result = [row.turn for row in selection]
            inactive = await asyncio.to_thread(self.repo.inactive_source_turn_ids, scope, [t.turn_id for t in result], as_of=at)
            result = [t for t in result if t.turn_id not in inactive and can_cite_source(t, scope)
                      and (at is None or t.created_at <= at)]
        return result

    async def _scene_query_vectors(self, queries):
        return await asyncio.to_thread(self.embedding.encode, queries, is_query=True)

    async def index_turns(self, scope, turns, *, concurrency=1):
        scoped = {t.turn_id: t for t in turns if can_cite_source(t, scope) and t.content.strip()}
        async with self.turn_index_write:
            known = await asyncio.to_thread(self.vectors.get_turn_vectors, scope, list(scoped))
            missing = [t for key, t in scoped.items() if key not in known]
            vectors = await self.embedding.embed_documents([t.content for t in missing])
            await asyncio.to_thread(self.vectors.upsert_turns, zip(missing, vectors, strict=True))
            known.update((t.turn_id, v) for t, v in zip(missing, vectors, strict=True))
            return known

    async def rebuild_vector_index(self):
        def rebuild():
            def entries(items):
                vectors = self.embedding.encode([item.content for item in items])
                return zip(items, vectors, strict=True)

            return self.vectors.replace_authority(
                lambda: entries(self.repo.iter_memories()), lambda: entries(self.repo.iter_turns()),
            )

        async with self.index_write:
            count = await asyncio.to_thread(rebuild)
            self.hybrid_status = "ready" if count else "lexical_until_indexed"
            return count
