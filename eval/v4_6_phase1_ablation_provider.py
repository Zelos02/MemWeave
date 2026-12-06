"""Authorize and account for Episode-only DashScope calls in the Phase 1 ablation."""

import base64
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os

import httpx

from eval.benchmark_runtime import usage_total
from eval.v4_5_locomo100_diagnose import RecordedReranker
from memweave.llm import OpenAIEmbedding, OpenAIReranker


DASHSCOPE_HOST = "dashscope.aliyuncs.com"
EMBEDDING_BATCH = 10
RERANK_DOCUMENT_CAP = 48
_authorized = ContextVar("phase1_authorized_provider_request", default=None)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


@contextmanager
def authorized(route, target, inputs):
    old = _authorized.set((route, target, inputs))
    try:
        yield
    finally:
        _authorized.reset(old)


class ProviderLedger:
    def __init__(self, path):
        self.path = path
        self.starts = {}
        self.receipts = {}
        self.requests = {}
        self.replayed = Counter()
        if path.is_file():
            with path.open("rb") as stream:
                for line in stream:
                    if not line.endswith(b"\n"):
                        raise ValueError("The Phase 1 provider ledger contains an incomplete record")
                    self._apply(json.loads(line))

    def _apply(self, row):
        key = row["id"]
        if row["kind"] == "start":
            if key != len(self.starts) + 1 or row["key"] in self.requests:
                raise ValueError("Invalid or duplicate Phase 1 provider start")
            self.starts[key] = row
            self.requests[row["key"]] = key
        elif row["kind"] == "receipt" and key in self.starts and key not in self.receipts:
            self.receipts[key] = row
        else:
            raise ValueError("Invalid Phase 1 provider settlement")

    def append(self, row):
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._apply(row)

    def reusable(self, key, route):
        request_id = self.requests.get(key)
        if request_id is None:
            return None
        row = self.receipts.get(request_id, {})
        if row.get("body") is None or row.get("tokens") is None or not 200 <= row.get("status", 0) < 300:
            raise ValueError("A previously sent Phase 1 request lacks a usable provider receipt")
        self.replayed[route] += 1
        return httpx.Response(row["status"], content=base64.b64decode(row["body"], validate=True),
                              headers={"content-type": "application/json"})

    def snapshot(self):
        routes = {}
        for name in ("episode_embedding", "rerank"):
            sent = [key for key, row in self.starts.items() if row["route"] == name]
            reported = [self.receipts[key]["tokens"] for key in sent if self.receipts.get(key, {}).get("tokens") is not None]
            routes[name] = {"requests": len(sent), "reported_requests": len(reported), "reported_tokens": sum(reported),
                            "resumed_receipts": self.replayed[name],
                            "input_items": sum(self.starts[key]["input_items"] for key in sent)}
        unconfirmed = [row for key, row in self.starts.items() if self.receipts.get(key, {}).get("tokens") is None]
        return {"routes": routes, "unconfirmed_requests": unconfirmed, "deepseek_chat_requests": 0,
                "deepseek_judge_requests": 0, "consolidation_requests": 0, "new_raw_turn_embeddings": 0}


class EpisodeOnlyTransport(httpx.AsyncBaseTransport):
    def __init__(self, settings, ledger, inner):
        self.inner, self.ledger = inner, ledger
        embedding_url = httpx.URL(settings.embedding.base_url.rstrip("/") + "/embeddings")
        rerank_url = OpenAIReranker(None, settings.rerank).url
        self.routes = {"episode_embedding": (embedding_url, settings.embedding.model), "rerank": (rerank_url, settings.rerank.model)}
        if any(url.scheme != "https" or url.host != DASHSCOPE_HOST or url.port not in (None, 443)
               or url.username or url.password or url.query for url, _ in self.routes.values()):
            raise ValueError("Phase 1 accepts only HTTPS DashScope Embedding and Rerank origins")
        if embedding_url.path.rstrip("/").rsplit("/", 1)[-1] != "embeddings" or rerank_url.path.rstrip("/").rsplit("/", 1)[-1] not in {
            "rerank", "reranks", "text-rerank",
        }:
            raise ValueError("Invalid Phase 1 provider endpoint")

    async def aclose(self):
        if self.inner is not None:
            await self.inner.aclose()

    async def handle_async_request(self, request):
        active = _authorized.get()
        if active is None:
            raise RuntimeError("Phase 1 transport received a request outside its authorized lane")
        route, target, expected = active
        if route not in self.routes:
            raise RuntimeError("Phase 1 transport does not permit this route")
        url, model = self.routes[route]
        if request.url != url or request.method != "POST":
            raise RuntimeError("Phase 1 transport rejected an unexpected provider endpoint")
        payload = json.loads(await request.aread())
        if payload.get("model") != model:
            raise RuntimeError("Phase 1 transport rejected an unexpected provider model")
        if route == "episode_embedding":
            if payload.get("input") != expected or payload.get("encoding_format") != "float" or not 1 <= len(expected) <= EMBEDDING_BATCH:
                raise RuntimeError("Episode embedding request differs from the authorized source documents")
            input_count = len(expected)
        else:
            body = payload.get("input", payload)
            top_n = payload.get("parameters", payload).get("top_n")
            if [body.get("query"), body.get("documents")] != expected or top_n != len(expected[1]) or not 2 <= top_n <= RERANK_DOCUMENT_CAP:
                raise RuntimeError("Rerank request differs from the authorized frozen query and candidate documents")
            input_count = top_n
        key = digest([route, target, str(url), payload])
        prior = self.ledger.reusable(key, route)
        if prior is not None:
            return prior
        if self.inner is None:
            raise RuntimeError("This invocation permits local receipt replay only")
        if route == "rerank" and any(row["route"] == route and row["target"] == target for row in self.ledger.starts.values()):
            raise RuntimeError(f"The frozen ON question {target} already dispatched a new Rerank request")
        request_id = len(self.ledger.starts) + 1
        self.ledger.append({"kind": "start", "id": request_id, "key": key, "route": route, "target": target, "input_items": input_count})
        request.headers["accept-encoding"] = "identity"
        response = await self.inner.handle_async_request(request)
        content = await response.aread()
        try:
            tokens = usage_total(json.loads(content))
        except (ValueError, AttributeError, TypeError):
            tokens = None
        self.ledger.append({"kind": "receipt", "id": request_id, "tokens": tokens, "status": response.status_code,
                            "body": base64.b64encode(content).decode("ascii") if response.is_success and tokens is not None else None})
        if response.is_success and tokens is None:
            raise RuntimeError("DashScope returned no authoritative usage for a Phase 1 request")
        return response


class FrozenQueriesAndEpisodes:
    def __init__(self, frozen, live):
        self.frozen, self.live = frozen, live
        self.queries = set()
        self.episodes_by_scope = {}
        self.episode_requests = Counter()
        self.episode_vectors = {}
        self.active_scope = None

    async def embed(self, texts):
        scope = self.active_scope
        if scope is None:
            if len(texts) != 1 or texts[0] not in self.frozen.vectors:
                raise RuntimeError("Query embedding is restricted to the 100 recorded questions")
            self.queries.add(texts[0])
            return await self.frozen.embed(texts)
        if not texts or not set(texts).issubset(self.episodes_by_scope[scope]):
            raise RuntimeError("Episode embedding input was absent from the temporary authority Episode inventory")
        distinct = list(dict.fromkeys(texts))
        missing = [body for body in distinct if body not in self.episode_vectors]
        for start in range(0, len(missing), EMBEDDING_BATCH):
            batch = missing[start:start + EMBEDDING_BATCH]
            with authorized("episode_embedding", scope, batch):
                vectors = await self.live.embed(batch)
            self.episode_vectors.update(zip(batch, vectors, strict=True))
            self.episode_requests[scope] += len(batch)
        return [list(self.episode_vectors[body]) for body in texts]


class PairedReranker:
    def __init__(self, model, questions, live, *, enabled):
        self.archived = RecordedReranker(model)
        self.model, self.questions, self.live, self.enabled = model, questions, live, enabled
        self.recorded_queries = set()
        self.new_queries = set()

    async def rerank(self, query, documents):
        if query not in self.questions:
            raise RuntimeError("Phase 1 Rerank query is absent from the frozen question set")
        if len(documents) <= 1:
            return [1.0] if documents else []
        key = hashlib.sha256(json.dumps([self.model, query, documents], ensure_ascii=False).encode()).hexdigest()
        qid = self.questions[query]
        if key in self.archived.records:
            self.recorded_queries.add(qid)
            return await self.archived.rerank(query, documents)
        if not self.enabled or self.live is None or qid in self.new_queries:
            raise RuntimeError(f"No exact historical Rerank response for {qid} with Episode OFF")
        with authorized("rerank", qid, [query, documents]):
            scores = await self.live.rerank(query, documents)
        self.new_queries.add(qid)
        return scores
