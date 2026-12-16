"""Explicit SQLite vector backend for the existing fake and OpenAI providers."""
import asyncio
import hashlib
import json
import logging

from memweave.core.memory import MemoryService
from memweave.storage.sqlite_vec_store import SQLiteVecStore

logger = logging.getLogger(__name__)


def provider_index(config, encoder):
    identity = [config.mode, type(encoder).__module__, type(encoder).__qualname__,
                getattr(encoder, "fingerprint", None)]
    if config.mode == "openai":
        identity.extend([config.embedding.base_url.rstrip("/"), config.embedding.model])
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return SQLiteVecStore(config.sqlite_path, getattr(encoder, "dimension", None), fingerprint=fingerprint)


class SQLiteVecMemory(MemoryService):
    async def ingest_agent_event(self, scope, draft, token_count, *, details=None):
        # No provider call while a SQLite writer is reserved. An accepted explicit
        # event stores exactly this content as both the raw turn and the fact.
        vector, = await self.embedding.embed([draft.content])

        def commit(db, turn, memory):
            if turn.content != draft.content or memory.content != draft.content:
                raise ValueError("Source and indexed content differ")
            self.vectors.write_source(db, turn, memory, [vector])

        async with self.index_write:
            turn, result = await asyncio.to_thread(
                self.repo.ingest_agent_event, scope, draft, token_count, details=details, index_source=commit,
            )
        if not result.idempotent_replay:
            await self._index_write(scope, result, draft.content, source=turn, vectors_committed=True)
        return turn, result

    async def sync_results(self, results):
        memories = [r.memory for r in results if r.memory and r.audit.action in {"ADD", "UPDATE", "MERGE"}]
        if not memories:
            return
        try:
            async with self.index_write:
                vectors = await self.embedding.embed([m.content for m in memories])
                await asyncio.to_thread(self.vectors.upsert_memories, zip(memories, vectors, strict=True))
        except Exception:
            logger.warning("Derived SQLite batch rolled back. Rebuild the index after recovery.", exc_info=True)

    async def rebuild_vector_index(self):
        async with self.index_write, self.turn_index_write:
            memories = await asyncio.to_thread(self.repo.iter_memories)
            turns = await asyncio.to_thread(self.repo.iter_turns)
            entries = await self._embed_rows(memories)
            raw = await self._embed_rows([t for t in turns if t.content.strip()])

            def check_snapshot():
                # replace_authority has already reserved the writer.
                if self.repo.iter_memories() != memories or self.repo.iter_turns() != turns:
                    raise RuntimeError("SQLite changed during embedding. Retry the rebuild.")
                return entries

            await asyncio.to_thread(self.vectors.replace_authority, check_snapshot, lambda: raw)
            return len(entries)
