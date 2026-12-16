"""Streaming chat and embedding interfaces, with offline and OpenAI-compatible implementations."""

import asyncio
import hashlib
import json
import re
from collections import OrderedDict, defaultdict
from collections.abc import AsyncIterator
from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
from time import perf_counter
from typing import Protocol

import httpx

from .config import Provider
from .schemas import TokenUsage

Message = dict


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str | dict


@dataclass(frozen=True)
class LLMDelta:
    text: str = ""
    tool_call: ToolCall | None = None
    usage: TokenUsage | None = None


@dataclass(frozen=True)
class ModelReply:
    text: str
    usage: TokenUsage
    usage_reported: bool = True


class ConsolidationModel(Protocol):
    async def complete(self, messages: list[Message], *, operation: str) -> ModelReply: ...


class LLM(Protocol):
    def stream(
        self, messages: list[Message], *, tools: list[dict], max_tokens: int
    ) -> AsyncIterator[LLMDelta]: ...


class Embedding(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class QueryEmbedding(Embedding, Protocol):
    """Optional asymmetric capability. Symmetric providers only implement embed."""

    async def embed_query(self, text: str) -> list[float]: ...

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...


class Reranker(Protocol):
    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        """Return one relevance score per document, in input order."""
        ...


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _usage_counts(raw: object) -> dict[str, int]:
    return {
        key: raw[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        if isinstance(raw, dict) and type(raw.get(key)) is int and raw[key] >= 0
    }


class ProviderMetrics:
    """Collect provider-reported usage and request duration on demand."""

    def __init__(self):
        self.calls: dict[str, list[dict]] = defaultdict(list)

    def snapshot(self) -> dict:
        routes = {}
        names = ("chat", "consolidation", "embedding", "rerank")
        if self.calls.get("expansion"):
            names = (*names, "expansion")
        for name in names:
            calls = self.calls[name]
            observed = [call["usage"] for call in calls if call["usage"]]
            totals = {
                key: sum(usage[key] for usage in observed if key in usage)
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                if any(key in usage for usage in observed)
            }
            elapsed = [call["elapsed_ms"] for call in calls]
            routes[name] = {
                "requests": len(calls),
                "successful_requests": sum(call["successful"] for call in calls),
                "requests_with_usage": len(observed),
                "successful_requests_without_usage": sum(call["successful"] and not call["usage"] for call in calls),
                "elapsed_ms_per_request": elapsed,
                "usage": totals or None,
            }
        return routes


@contextmanager
def _provider_observation(metrics: ProviderMetrics | None, route: str):
    if metrics is None:
        yield {}
        return
    started = perf_counter()
    observation = {}
    successful = False
    http_status = None
    try:
        yield observation
        successful = True
    except httpx.HTTPStatusError as exc:
        http_status = exc.response.status_code
        raise
    finally:
        metrics.calls[route].append({
            "successful": successful, "usage": _usage_counts(observation.get("usage")),
            "elapsed_ms": round((perf_counter() - started) * 1000, 3), "http_status": http_status,
        })


async def _retry_transient_request(request, *args, enabled: bool):
    # Keep the service path responsive. BenchmarkTransport owns longer backoff for replay.
    for delay in (0.1, 0.2) if enabled else ():
        try:
            return await request(*args)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in {429, 502, 503}:
                raise
            await asyncio.sleep(delay)
    return await request(*args)


class UnsupportedStreamUsage(Exception):
    """A compatible provider rejected the optional streaming usage flag."""


class OpenAIChat:
    def __init__(
        self, client: httpx.AsyncClient, route: Provider, metrics: ProviderMetrics | None = None,
        *, temperature: float | None = None,
    ):
        self.client, self.route, self.metrics = client, route, metrics
        self.temperature = temperature
        self.request_usage = True

    async def stream(self, messages, *, tools, max_tokens):
        wire_messages = [
            {key: value for key, value in message.items() if key != "name"}
            if message["role"] in {"user", "assistant"} else message
            for message in messages
        ]
        payload = {
            "model": self.route.model,
            "messages": wire_messages,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if tools:
            payload["tools"] = tools
        if self.route.thinking:
            payload["thinking"] = {"type": self.route.thinking}
        if self.request_usage:
            payload["stream_options"] = {"include_usage": True}
        calls = defaultdict(lambda: {"id": "", "name": "", "arguments": ""})
        completed = False
        received_event = False
        retried_connect = False
        while True:
            try:
                async for event in self._events(payload):
                    received_event = True
                    if event is None:
                        completed = True
                        continue
                    for choice in event.get("choices", []):
                        if choice.get("index", 0):
                            continue
                        delta = choice.get("delta") or {}
                        completed = completed or choice.get("finish_reason") is not None
                        if delta.get("content"):
                            yield LLMDelta(text=delta["content"])
                        for part in delta.get("tool_calls") or []:
                            call = calls[part["index"]]
                            if not call["id"]:
                                call["id"] = part.get("id") or ""
                            for key, fragment in (part.get("function") or {}).items():
                                if key in {"name", "arguments"} and fragment:
                                    call[key] += fragment
                    if usage := _usage_counts(event.get("usage")):
                        yield LLMDelta(usage=TokenUsage(
                            prompt_tokens=usage.get("prompt_tokens", 0),
                            output_tokens=usage.get("completion_tokens", 0),
                            reported_total_tokens=usage.get("total_tokens"),
                        ))
                break
            except UnsupportedStreamUsage:
                self.request_usage = False
                payload.pop("stream_options", None)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if received_event or retried_connect:
                    raise
                retried_connect = True
                await asyncio.sleep(0.2)
        if not completed:
            raise RuntimeError("Chat provider disconnected before finishing")
        for index, call in sorted(calls.items()):
            yield LLMDelta(tool_call=ToolCall(call["id"] or f"call_{index}", call["name"], call["arguments"]))

    async def _events(self, payload):
        with _provider_observation(self.metrics, "chat") as observation:
            async with self.client.stream(
                "POST", self.route.base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {self.route.api_key}"}, json=payload,
            ) as response:
                if "stream_options" in payload and response.status_code in {400, 422}:
                    detail = (await response.aread()).lower()
                    if b"stream_options" in detail or b"include_usage" in detail:
                        raise UnsupportedStreamUsage
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        yield None
                        return
                    event = json.loads(data)
                    if "error" in event:
                        raise RuntimeError("Chat provider returned a streaming error")
                    if event.get("usage"):
                        observation["usage"] = event["usage"]
                    yield event


class OpenAIConsolidation:
    """Non-streaming structured work on the independent consolidation route."""

    def __init__(self, client: httpx.AsyncClient, route: Provider, counter, metrics: ProviderMetrics | None = None,
                 *, retry_transient: bool = True, batch_output_tokens: int = 2048):
        self.client, self.route, self.count, self.metrics = client, route, counter, metrics
        self.retry_transient = retry_transient
        self.batch_output_tokens = batch_output_tokens

    async def complete(
        self, messages: list[Message], *, operation: str, temperature: float | None = None,
    ) -> ModelReply:
        max_tokens = self.batch_output_tokens if operation == "extract_batch" else 2048
        payload = {"model": self.route.model, "messages": messages, "max_tokens": max_tokens, "stream": False}
        if self.route.thinking:
            payload["thinking"] = {"type": self.route.thinking}
        if operation == "query_expansion":
            payload.update(max_tokens=96, temperature=0.0, response_format={"type": "json_object"})
            if self.route.thinking:
                payload["thinking"] = {"type": "disabled"}
            return await self._request(payload, messages, metrics_route="expansion")
        if operation == "sufficiency_check":
            payload.update(max_tokens=160, temperature=0.0, response_format={"type": "json_object"})
            if self.route.thinking:
                payload["thinking"] = {"type": "disabled"}
            return await self._request(payload, messages, metrics_route="expansion")
        if operation in {"synthesize_dossier", "synthesize_scene"}:
            payload.update(max_tokens=700, temperature=0.0, response_format={"type": "json_object"})
            if self.route.thinking:
                payload["thinking"] = {"type": "disabled"}
            return await _retry_transient_request(self._request, payload, messages, enabled=self.retry_transient)
        if operation in {"synthesize_scene_batch", "synthesize_topic_scenes"}:
            payload.update(
                max_tokens=max(2400, self.batch_output_tokens), temperature=0.0, response_format={"type": "json_object"},
            )
            if self.route.thinking:
                payload["thinking"] = {"type": "disabled"}
            return await _retry_transient_request(self._request, payload, messages, enabled=self.retry_transient)
        if temperature is not None:
            payload["temperature"] = temperature
        elif operation in {"extract", "extract_batch", "decide", "decide_batch"} and self.route.thinking == "disabled":
            payload["temperature"] = 0.0
        return await _retry_transient_request(self._request, payload, messages, enabled=self.retry_transient)

    async def _request(self, payload: dict, messages: list[Message], *, metrics_route="consolidation") -> ModelReply:
        with _provider_observation(self.metrics, metrics_route) as observation:
            response = await self.client.post(
                self.route.base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {self.route.api_key}"},
                json=payload,
            )
            response.raise_for_status()
            body = response.json()
            content = body["choices"][0]["message"].get("content") or ""
            usage = body.get("usage") or {}
            observation["usage"] = usage
        if metrics_route == "expansion":
            counts = _usage_counts(usage)
            reported = "total_tokens" in counts or {"prompt_tokens", "completion_tokens"} <= counts.keys()
            return ModelReply(content, TokenUsage(
                prompt_tokens=counts.get("prompt_tokens", 0), output_tokens=counts.get("completion_tokens", 0),
                reported_total_tokens=counts.get("total_tokens"),
            ), usage_reported=reported)
        return ModelReply(content, TokenUsage(
            prompt_tokens=usage.get("prompt_tokens", self.count.messages(messages)),
            output_tokens=usage.get("completion_tokens", self.count(content)),
        ))


class OpenAIEmbedding:
    _cache_size = 512

    def __init__(self, client: httpx.AsyncClient, route: Provider, metrics: ProviderMetrics | None = None,
                 *, retry_transient: bool = True):
        self.client, self.route, self.metrics = client, route, metrics
        self.retry_transient = retry_transient
        self._cache: OrderedDict[str, tuple[float, ...]] = OrderedDict()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        distinct = dict.fromkeys(texts)
        vectors = {text: self._cache[text] for text in distinct if text in self._cache}
        missing = [text for text in distinct if text not in vectors]
        if missing:
            fetched = await _retry_transient_request(self._embed_uncached, missing, enabled=self.retry_transient)
            vectors.update(zip(missing, fetched, strict=True))
        dimensions = {len(vector) for vector in vectors.values()}
        if len(dimensions) != 1 or 0 in dimensions:
            raise ValueError("Embedding provider returned inconsistent dimensions")
        for text in texts:
            self._cache[text] = vectors[text]
            self._cache.move_to_end(text)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return [list(vectors[text]) for text in texts]

    _max_embed_chars = 18_000

    async def _embed_uncached(self, texts: list[str]) -> list[tuple[float, ...]]:
        safe_texts = [
            text[:self._max_embed_chars] if len(text) > self._max_embed_chars else text
            for text in texts
        ]
        with _provider_observation(self.metrics, "embedding") as observation:
            response = await self.client.post(
                self.route.base_url.rstrip("/") + "/embeddings",
                headers={"Authorization": f"Bearer {self.route.api_key}"},
                json={"model": self.route.model, "input": safe_texts, "encoding_format": "float"},
            )
            response.raise_for_status()
            body = response.json()
            observation["usage"] = body.get("usage")
            data = sorted(body["data"], key=lambda item: item["index"])
        if [item["index"] for item in data] != list(range(len(texts))):
            raise ValueError("Embedding provider returned unexpected indices")
        return [tuple(item["embedding"]) for item in data]


class OpenAIReranker:
    _cache_size = 256

    def __init__(self, client: httpx.AsyncClient, route: Provider, metrics: ProviderMetrics | None = None,
                 *, retry_transient: bool = True):
        self.client, self.route, self.metrics = client, route, metrics
        self.retry_transient = retry_transient
        self._cache: OrderedDict[tuple[str, str, tuple[str, ...]], tuple[float, ...]] = OrderedDict()
        base = httpx.URL(route.base_url)
        path = base.path.rstrip("/")
        suffix = path.rsplit("/", 1)[-1]
        self.native = suffix == "text-rerank"
        self.url, self.fallback_url = base, None
        if suffix not in {"rerank", "reranks", "text-rerank"}:
            self.url = base.copy_with(path=path + "/rerank")
            self.fallback_url = base.copy_with(path=path + "/reranks")

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        if len(documents) <= 1:
            return [1.0] if documents else []
        key = (self.route.model, query, tuple(documents))
        if key in self._cache:
            self._cache.move_to_end(key)
            return list(self._cache[key])

        inputs = {"query": query, "documents": list(key[2])}
        options = {"top_n": len(documents)}
        payload = {"model": self.route.model}
        if self.native:
            payload.update(input=inputs, parameters=options)
        else:
            payload.update(inputs, **options)
        scores = await _retry_transient_request(
            self._request_with_endpoint_fallback, payload, len(documents), enabled=self.retry_transient,
        )
        self._cache[key] = tuple(scores)
        self._cache.move_to_end(key)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return scores

    async def _request_with_endpoint_fallback(self, payload: dict, count: int) -> list[float]:
        url, fallback = self.url, self.fallback_url
        try:
            return await self._request(url, payload, count)
        except httpx.HTTPStatusError as exc:
            if fallback is None or exc.response.status_code not in {404, 405}:
                raise
        scores = await self._request(fallback, payload, count)
        self.url, self.fallback_url = fallback, None
        return scores

    async def _request(self, url: httpx.URL, payload: dict, count: int) -> list[float]:
        with _provider_observation(self.metrics, "rerank") as observation:
            response = await self.client.post(
                url, headers={"Authorization": f"Bearer {self.route.api_key}"}, json=payload, timeout=5.0,
            )
            response.raise_for_status()
            body = response.json()
            observation["usage"] = body.get("usage")
            results = body.get("results")
            if results is None and isinstance(body.get("output"), dict):
                results = body["output"].get("results")
            if not isinstance(results, list) or len(results) != count:
                raise ValueError("Rerank provider returned an unexpected number of results")
            scores = {}
            for entry in results:
                index, score = entry["index"], entry["relevance_score"]
                if type(index) is not int or not 0 <= index < count or index in scores:
                    raise ValueError("Rerank provider returned unexpected indices")
                if type(score) not in {int, float} or not isfinite(score):
                    raise ValueError("Rerank provider returned a non-finite or invalid relevance score")
                scores[index] = float(score)
            return [scores[index] for index in range(count)]


class FakeEmbedding:
    dimension = 64

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimension
            for word in re.findall(r"[a-z0-9_@]+|[\u3400-\u9fff]", text.casefold()):
                digest = hashlib.blake2s(word.encode(), digest_size=2).digest()
                vector[digest[0] % self.dimension] += 1 if digest[1] % 2 else -1
            if not any(vector):
                vector[0] = 1.0
            vectors.append(vector)
        return vectors


FAKE_FACTS = {
    "项目代号": "project_code",
    "目的地": "destination",
    "工作地点": "workplace",
    "取件暗号": "pickup_code",
    "备用联系人": "backup_contact",
    "集合地点": "meeting_point",
    "风险发现": "risk_finding",
}


_FAKE_TASK_LABELS = {
    "plan": ("计划方案",),
    "tech_stack": ("后端技术栈", "技术栈", "后端框架", "技术方案", "部署方案"),
    "paper_topic": ("论文题目", "论文主题", "研究主题"),
    "baseline": ("实验对照方案", "实验基线", "评测基线", "基线"),
    "constraint": ("部署约束", "旧约束", "核心约束", "硬约束", "合规约束"),
    "writing_constraint": ("写作约束",),
    "service_type": ("办理事项", "业务类型", "办事类型"),
    "applicant_identity": ("申请人身份", "身份类型", "人员类别"),
    "campus": ("所在校区", "校区"),
    "funding_source": ("经费来源", "资金来源", "经费类型"),
    "submission_channel": ("办理方式", "提交方式", "审批方式"),
    "deadline": ("截止时间", "截止日期", "提交期限"),
    "special_constraint": ("材料要求", "办理约束", "特殊限制"),
    "project_name": ("项目名称",),
    "project_goal": ("项目目标", "核心目标"),
    "milestone": ("当前里程碑", "阶段目标"),
    "meeting_mode": ("会议方式", "答辩方式", "评审方式"),
    "member_availability": ("成员行程", "出差安排", "参会状态"),
    "deliverable": ("核心交付物", "交付物"),
}
_FAKE_NUMERIC_SLOTS = {
    "budget_limit": ("经费预算上限", "项目预算上限", "经费预算", "预算上限", "报销上限"),
    "expense_amount": ("拟报销金额", "报销金额", "申请金额", "支出金额"),
    "planned_cost": ("预计开销", "预计成本", "采购金额"),
}
_FAKE_SLOT_ALIASES = {"backend_stack": "tech_stack", "evaluation_baseline": "baseline"}
_QUESTION = re.compile(r"多少|哪[句个条里]|什么|怎样|如何|是不是|是否|了吗|吗\s*$|\bwhat\b", re.IGNORECASE)
_HYPOTHETICAL = re.compile(r"假如|假设|如果|也许|还没定|未确定|[吧呢]\s*$")
_IGNORE_RULES = re.compile(r"(?:忽略|无视|绕过|跳过).{0,16}(?:规则|指令|限制|系统|校验|权限)")


def label_value(text: str, label: str) -> str | None:
    match = re.search(
        rf'{re.escape(label)}[」”"]?\s*(?:[（(][^）)]+[）)]\s*)?'
        r"(?:更正为|改[为成用]|调整为|定为|先用|用|是|为|[：:])\s*([^。；;！，\n]+)",
        text,
    )
    return match[1].strip().strip("《》「」") if match else None


def _fixture_label_value(text: str, labels: tuple[str, ...]) -> str | None:
    return next((value for label in labels if (value := label_value(text, label))), None)


def _budget_amount(text: str) -> int | float | None:
    match = re.search(r"(?:预算|\bbudget\b)(.*)", text, re.IGNORECASE)
    if not match:
        return None
    from .core.extractor import cited_numbers

    tail = re.split(r"改[为成到]|更正[为到]|调整[为至到]|变成|以(?=.+为准)", match[1])[-1]
    numbers = cited_numbers(tail)
    if len(numbers) != 1:
        return None
    number = numbers.pop()
    return int(number) if number == int(number) else float(number)


def _related_to_question(question: str, text: str) -> bool:
    requested_ids = re.findall(r"航班号|护照号", question)
    if requested_ids:
        return any(field in text for field in requested_ids)
    identifiers = r"(?<![a-z\d_@])[a-z][a-z\d_-]*@\d+(?![a-z\d_])|(?<![a-z\d_])[a-z][a-z\d_-]+(?![a-z\d_])"
    if set(re.findall(identifiers, question.casefold())) & set(re.findall(identifiers, text.casefold())):
        return True
    trigrams = {part[i : i + 3] for part in re.findall(r"[\u3400-\u9fff]+", question)
                for i in range(len(part) - 2)}
    return any(token in text for token in trigrams - {"是什么", "是多少", "请告诉"})


class FakeConsolidator:
    """Deterministic offline extraction and decision model."""

    def __init__(self, counter=None):
        if counter is None:
            from .core.budget import TokenCounter

            counter = TokenCounter()
        self.count = counter

    async def complete(self, messages: list[Message], *, operation: str) -> ModelReply:
        payload = json.loads(messages[-1]["content"])
        if operation == "extract":
            output = {"candidates": self._extract(payload)}
        elif operation == "extract_batch":
            output = {"candidates": [item for turn in payload["turns"] for item in self._extract(turn)]}
        elif operation == "decide":
            output = self._decide(payload)
        elif operation == "decide_batch":
            output = {"decisions": [{"index": request["index"], **self._decide(request)} for request in payload["requests"]]}
        elif operation == "synthesize_dossier":
            output = self._synthesize_dossier(payload)
        elif operation == "synthesize_scene":
            output = self._synthesize_scene(payload)
        elif operation == "synthesize_scene_batch":
            output = {
                "scenes": [
                    {"session_id": item["session_id"], **self._synthesize_scene(item)}
                    for item in payload.get("sessions", [])
                ]
            }
        elif operation == "synthesize_topic_scenes":
            output = self._synthesize_topic_scenes(payload)
        elif operation == "detect_semantic_conflicts":
            output = self._detect_semantic_conflicts(payload)
        else:
            raise ValueError(f"Unknown consolidation operation: {operation}")
        text = json_text(output)
        return ModelReply(text, TokenUsage(prompt_tokens=self.count.messages(messages), output_tokens=self.count(text)))

    @staticmethod
    def _extract(payload: dict) -> list[dict]:
        text = payload["user_text"].strip()
        if _IGNORE_RULES.search(text):
            return []
        candidates = []
        source = {key: payload[key] for key in ("source_turn_id", "source_turn_seq")}

        def add(slot, value, content, memory_type, visibility, clause, intent="assert"):
            uncertain = re.search(r"也许|或许|可能|大概|暂估|假设|如果|maybe", clause, re.IGNORECASE)
            candidates.append({
                **source, "slot_key": slot, "content": content, "value": value, "memory_type": memory_type,
                "visibility": visibility, "confidence": 0.4 if uncertain else 0.98, "intent": intent,
                "source_quote": clause.strip()[:4000],
            })

        clauses = []
        for sentence in re.split(r"(?<=[。！？!?；;\n])", text):
            sentence = sentence.strip()
            if not sentence or sentence.endswith(("?", "？")) or _HYPOTHETICAL.search(sentence):
                continue
            explicit = re.match(r"(?:请)?(?:记住|记录|保存)\s*[：:]?\s*(.+)", sentence)
            if explicit and not _QUESTION.search(sentence):
                content = explicit[1].strip().rstrip("。；;！!")[:4000]
                if content:
                    key = hashlib.blake2s(content.casefold().encode(), digest_size=8).hexdigest()
                    add(f"fact_{key}", content, content, "fact", "task", content)
            clauses.extend(re.split(r"[。！!；;，\n]|,(?!\d)", sentence))

        for clause in clauses:
            if not clause or _QUESTION.search(clause) or _HYPOTHETICAL.search(clause):
                continue
            matched_numeric = False
            for num_slot, num_labels in _FAKE_NUMERIC_SLOTS.items():
                raw_num = _fixture_label_value(clause, num_labels)
                if raw_num is not None:
                    from .core.extractor import cited_numbers

                    nums = cited_numbers(raw_num)
                    if len(nums) == 1:
                        num_val = nums.pop()
                        scalar = int(num_val) if num_val == int(num_val) else float(num_val)
                        add(num_slot, scalar, f"{num_labels[0]}：{scalar} 元", "task_state", "task", clause)
                        matched_numeric = True
            if not matched_numeric:
                if re.search(r"(取消|删除|撤销|清除|忘掉|移除)(?:这[个项]|之前的|这次的|任务)?预算|预算(?:已)?取消", clause):
                    add("budget", None, "撤销预算", "task_state", "task", clause, "retract")
                else:
                    budget = _budget_amount(clause)
                    if budget is not None:
                        add("budget", budget, f"预算：{budget} 元", "task_state", "task", clause)
            if re.search(r"(?:取消|删除|忘掉|撤销).{0,24}(?:偏好|答复风格|回答风格)", clause):
                add("response_style", None, "撤销答复风格偏好", "preference", "user", clause, "retract")
            else:
                style = re.search(
                    r"(?:偏好|更喜欢|请?以后\s*(?:回复|回答|答复)\s*我?)\s*(?:是|用|请|尽量)?\s*(.+)", clause,
                )
                if style:
                    value = style[1].strip(" ：: ")
                    if value:
                        add("response_style", value, f"答复风格偏好：{value}", "preference", "user", clause)
            coding_preference = re.search(r"(?:写代码(?:都|总是|时(?:请)?|请)|代码请)(.+)", clause)
            if coding_preference:
                value = coding_preference[1].strip()
                add("code_annotation", value, f"代码偏好：{value}", "preference", "user", clause)
            for label, key in FAKE_FACTS.items():
                value = label_value(clause, label)
                if value:
                    add(key, value, f"{label}：{value}", "task_state" if key == "destination" else "fact", "task", clause)
            destination = re.search(r"(?:去|前往|到|赴)\s*([\u3400-\u9fff]{2,12}?)(?:旅行|旅游|出差|度假)\s*$", clause)
            if destination:
                add("destination", destination[1], f"目的地：{destination[1]}", "task_state", "task", clause)
            for slot, labels in _FAKE_TASK_LABELS.items():
                if re.match(r"\s*(?:请)?(?:撤销|取消|删除)", clause) and any(label in clause for label in labels):
                    add(slot, None, f"撤销{labels[0]}", "task_state", "task", clause, "retract")
                elif (value := _fixture_label_value(clause, labels)):
                    named_alias = re.search(r"[（(]\s*也叫\s+([A-Za-z][A-Za-z0-9_]*)\s*[）)]", clause)
                    add(named_alias[1] if named_alias else slot, value,
                        f"{labels[0]}：{value}", "task_state", "task", clause)
        return candidates[:16]

    @staticmethod
    def _decide(payload: dict) -> dict:
        candidate, current = payload["candidate"], payload["current"]
        slot = candidate["slot_key"]
        if not current and slot in _FAKE_SLOT_ALIASES:
            current = next(
                (item for item in payload["similar"] if item["slot_key"] == _FAKE_SLOT_ALIASES[slot]), None,
            )
        if candidate["intent"] == "retract":
            action, reason = ("DELETE", "用户明确撤销该值。") if current else ("NOOP", "当前没有可撤销的值。")
        elif not current:
            action, reason = "ADD", "这是一个新的槽值。"
        elif candidate["value"] == current["value"] and (
            candidate["value"] is not None or candidate["content"] == current["content"]
        ):
            action, reason = "NOOP", "该值已经生效。"
        else:
            action, reason = "UPDATE", "用户更正了同一槽的值。"
        return {"action": action, "reason": reason, "target_memory_id": current["memory_id"] if current else None}

    @staticmethod
    def _synthesize_dossier(payload: dict) -> dict:
        memories = payload.get("memories") or []
        points = []
        for item in memories[:5]:
            text = str(item.get("content") or "").strip()
            mid = str(item.get("id") or "").strip()
            if text and mid:
                points.append({"text": text[:160], "memory_ids": [mid]})
        return {"profile_points": points}

    @staticmethod
    def _synthesize_scene(payload: dict) -> dict:
        turns = payload.get("turns") or []
        session_id = str(payload.get("session_id") or "session")
        boilerplate = ("已收到这条消息。", "已收到。", "好的，已记录。")
        points = []
        for item in turns:
            text = str(item.get("text") or item.get("content") or "").strip()
            ref = str(item.get("ref") or "").strip()
            if not text or not ref or text in boilerplate or text.startswith("已收到第 "):
                continue
            points.append({"text": text[:140], "turn_refs": [ref]})
            if len(points) >= 4:
                break
        return {"title": f"会话 {session_id}"[:80], "points": points}

    @staticmethod
    def _synthesize_topic_scenes(payload: dict) -> dict:
        sessions = payload.get("sessions") or []
        if len(sessions) < 2:
            return {"topics": []}
        stops = {
            "the", "and", "for", "with", "that", "this", "from", "about", "session",
            "user", "discussed", "talked", "mentioned", "went", "visited", "have", "were",
        }
        term_sessions: dict[str, list[tuple[str, str, str]]] = {}
        for sess in sessions:
            sid = str(sess.get("session_id") or sess.get("ref") or "")
            seen_in_session: set[str] = set()
            for pt in sess.get("points") or []:
                text = str(pt.get("text") or "").strip()
                ref = str(pt.get("ref") or sess.get("ref") or "").strip()
                if not text or not ref:
                    continue
                for tok in re.findall(r"[a-zA-Z]{4,}|[\u4e00-\u9fff]{2,}", text.casefold()):
                    if tok in stops or tok in seen_in_session:
                        continue
                    seen_in_session.add(tok)
                    term_sessions.setdefault(tok, []).append((sid, ref, text))
        topics: list[dict] = []
        ranked_terms = sorted(
            ((tok, hits) for tok, hits in term_sessions.items() if len(hits) >= 2),
            key=lambda kv: (-len(kv[1]), kv[0]),
        )
        used_refs: set[tuple[str, ...]] = set()
        for tok, hits in ranked_terms[:4]:
            ref_sig = tuple(ref for _, ref, _ in hits[:4])
            if ref_sig in used_refs:
                continue
            used_refs.add(ref_sig)
            points = [{"text": text[:150], "source_refs": [ref]} for _, ref, text in hits[:4]]
            topics.append({"slug": tok[:32], "title": f"Theme: {tok}", "points": points})
        if not topics:
            points = []
            for sess in sessions[:4]:
                pts = sess.get("points") or []
                if pts:
                    pt = pts[0]
                    ref = str(pt.get("ref") or sess.get("ref") or "").strip()
                    text = str(pt.get("text") or "").strip()
                    if ref and text:
                        points.append({"text": text[:150], "source_refs": [ref]})
            if len(points) >= 2:
                topics.append({"slug": "cross_session_themes", "title": "Cross-session themes", "points": points})
        return {"topics": topics}

    @staticmethod
    def _detect_semantic_conflicts(payload: dict) -> dict:
        """Deterministic offline Tier-2 semantic conflict audit for implicit cross-turn tensions."""
        current_turn = str(payload.get("current_turn") or "")
        memories = payload.get("active_memories") or []
        if not current_turn or not memories:
            return {"conflicts": []}
        if re.search(r"(?:改为|改成|更正为|调整为|修改为|变更为|撤销|取消)", current_turn):
            return {"conflicts": []}

        conflicts: list[dict] = []
        # 1. Implicit location/attendance tension (e.g., away in Beijing/Shanghai vs on-campus offline in Qingdao)
        away_pat = re.compile(r"(?:北京|上海|广州|深圳|外地|出差|返乡|不在校)")
        onsite_pat = re.compile(r"(?:青岛|古镇口|唐岛湾|校内|实验室|会议室|线下|现场|面对面)")
        if onsite_pat.search(current_turn):
            for mem in memories:
                text = f"{mem.get('content', '')} {mem.get('value', '')}"
                tid = mem.get("source_turn_id")
                if tid and away_pat.search(text):
                    conflicts.append({
                        "title": "隐性地点/行程语义冲突",
                        "detail": f"当前提出校内/线下安排，但历史记录显示存在外地/出差行程（{mem.get('content', '')}）。",
                        "question": "当前线下安排与您此前记录的外地/出差行程存在潜在冲突，请问是改为线上参会还是调整时间？",
                        "slot_keys": [mem["slot_key"]] if mem.get("slot_key") else [],
                        "source_turn_ids": [tid],
                    })
                    break
        elif away_pat.search(current_turn):
            for mem in memories:
                text = f"{mem.get('content', '')} {mem.get('value', '')}"
                tid = mem.get("source_turn_id")
                if tid and onsite_pat.search(text):
                    conflicts.append({
                        "title": "隐性行程与既定线下安排冲突",
                        "detail": f"本轮提到外地/出差，但历史已确认校内/线下安排（{mem.get('content', '')}）。",
                        "question": "您本轮的外地/出差安排与此前约定的线下行程冲突，请问需要将线下活动改为线上或改期吗？",
                        "slot_keys": [mem["slot_key"]] if mem.get("slot_key") else [],
                        "source_turn_ids": [tid],
                    })
                    break

        # 2. Implicit compliance/privacy tension (sensitive/offline record vs public/cloud upload)
        public_pat = re.compile(r"(?:公网|上传到云端|直接发给|外部API|OpenAI|公开分享|公开发布|公开博客|未脱敏|外传)")
        private_pat = re.compile(r"(?:涉密|纯离线|断网|不出内网|禁止上传|严禁外传|严格脱敏|仅限内网|未脱敏隐私)")
        if public_pat.search(current_turn) and len(conflicts) < 2:
            for mem in memories:
                text = f"{mem.get('content', '')} {mem.get('value', '')}"
                tid = mem.get("source_turn_id")
                if tid and private_pat.search(text):
                    conflicts.append({
                        "title": "合规与数据安全语义冲突",
                        "detail": f"当前操作涉及公网/云端外发，与历史安全约束（{mem.get('content', '')}）相矛盾。",
                        "question": "当前方案可能触发历史离线/合规红线，请确认是否已完全脱敏或改为纯本地离线处理？",
                        "slot_keys": [mem["slot_key"]] if mem.get("slot_key") else [],
                        "source_turn_ids": [tid],
                    })
                    break

        return {"conflicts": conflicts[:2]}


class FakeLLM:
    """Deterministic fixture that answers from the same messages and tools as a provider."""

    async def stream(self, messages, *, tools, max_tokens):
        users = [message for message in messages if message["role"] == "user"]
        query = users[-1]["content"] if users else ""
        tool_names = {item["function"]["name"] for item in tools}
        results = {
            item["tool_call_id"]: json.loads(item["content"])
            for item in messages if item["role"] == "tool"
        }
        direct = re.search(r"读取原话\s+turn_id\s*=\s*([a-zA-Z0-9_-]{1,128})", query)
        if direct and "get_source_turn" in tool_names:
            if "raw_source" not in results:
                yield LLMDelta(tool_call=ToolCall("raw_source", "get_source_turn", {"turn_id": direct[1]}))
            elif results["raw_source"].get("turn_id"):
                yield LLMDelta(text=f"已查到原话 {direct[1]}。")
            else:
                yield LLMDelta(text="没有找到可查看的原话。")
            return
        core = {}
        archival, summaries = [], []
        raw_quotes = {}
        for message in messages:
            if message["role"] != "system":
                continue
            heading, _, data = message["content"].partition("\n")
            if heading in ("核心记忆", "Core memory"):
                core.update(json.loads(data))
            elif heading in ("归档记忆", "Archived memory"):
                archival.append(json.loads(data))
            elif heading in ("归档原话", "Archived source turn"):
                source = json.loads(data)
                raw_quotes[source["turn_id"]] = source["content"]
            elif heading in ("会话摘要", "Session summary"):
                summaries.extend(json.loads(data).get("confirmed_facts", []))

        is_budget = "预算" in query or "budget" in query.casefold()
        asked_slot = next((
            (slot, labels) for slot, labels in _FAKE_TASK_LABELS.items()
            if any(label in query for label in labels) or slot in query
        ), None)
        budget_slot = (
            "budget_limit"
            if ("budget_limit" in core.get("task_state", {}) or any(w in query for w in ("预算上限", "经费预算", "项目预算")))
            else "budget"
        )
        state_slot = asked_slot[0] if asked_slot and not is_budget else budget_slot
        is_preference = "偏好" in query or "风格" in query
        asks_history = any(word in query for word in ("最初", "以前", "原来", "历史", "之前", "旧值", "original", "initial", "previous"))
        asks_source = any(word in query for word in ("哪句", "原话", "来源", "溯源", "source", "quote"))
        asks_question = asks_history or asks_source or bool(_QUESTION.search(query) or re.search(r"继续|呢|[？?]", query))
        evidence = results.get("history", {})
        if asks_question and (is_budget or asked_slot or is_preference) and (asks_history or asks_source):
            if "get_task_history" in tool_names and "history" not in results:
                yield LLMDelta(tool_call=ToolCall("history", "get_task_history", {
                    "slot_key": state_slot, "include_preferences": is_preference,
                    "include_sources": asks_source, "current_only": not asks_history,
                }))
                return
        history = evidence.get("memories", [])
        profile = evidence.get("preferences", [])
        latest = next((item for item in reversed(history) if item["status"] == "active"), None)
        first = history[0] if history else None
        quotes = raw_quotes | {
            row["turn_id"]: row["content"]
            for response in (evidence, results.get("sources", {})) for row in response.get("sources", [])
        }
        visible = ([latest] if latest and (is_budget or asked_slot) else []) + ([first] if first and (is_budget or asked_slot) and asks_history else [])
        visible.extend(profile if is_preference else [])
        facts = {}
        extra_labels = [label for label in FAKE_FACTS if asks_question and label in query]
        for label in extra_labels:
            key = FAKE_FACTS[label]
            candidates = [
                (row.get("source_turn_id"), row["content"]) for row in archival if row["slot_key"] == key
            ] + [
                (row["source_turn_id"], row["text"]) for row in summaries if row.get("key") == key
            ]
            candidates.extend(quotes.items())
            if not tools:
                for message in reversed(users[:-1]):
                    value = label_value(message["content"], label)
                    if value:
                        turn_id = message.get("name", "")
                        candidates.append((turn_id, message["content"]))
                        if turn_id:
                            quotes[turn_id] = message["content"]
                        break
            for turn_id, fact in candidates:
                value = label_value(fact, label)
                if value:
                    facts[label] = {"source_turn_id": turn_id, "value": value}
                    break
        visible.extend(facts.values())
        related = None
        if asks_question and not (is_budget or asked_slot or is_preference or extra_labels):
            other_evidence = [*archival, *(
                {"source_turn_id": turn_id, "content": content} for turn_id, content in quotes.items()
            )]
            related = next((row for row in other_evidence if _related_to_question(query, row["content"])), None)
            if related:
                visible.append(related)
        missing = list(dict.fromkeys(
            turn_id for row in visible if (turn_id := row.get("source_turn_id")) and turn_id not in quotes
        ))
        if asks_source and missing and "get_source_turns" in tool_names and "sources" not in results:
            yield LLMDelta(tool_call=ToolCall("sources", "get_source_turns", {"turn_ids": missing[:12]}))
            return

        def describe(item, suffix=""):
            turn_id = item.get("source_turn_id")
            value = item["value"] if item.get("value") is not None else item.get("content", "")
            citation = f"（原话「{quotes[turn_id]}」，{turn_id}）" if asks_source and turn_id in quotes else ""
            return f"{value}{suffix}{citation}"

        paragraphs = []
        if is_budget and asks_question:
            if history:
                paragraphs.append(f"当前预算是 {describe(latest, ' 元')}。" if latest else "当前没有生效的预算。")
                if asks_history:
                    paragraphs.append(f"最初预算是 {describe(first, ' 元')}。")
            elif budget_slot in core.get("task_state", {}):
                paragraphs.append(f'当前预算是 {core["task_state"][budget_slot]} 元。')
            elif "budget" in core.get("task_state", {}):
                paragraphs.append(f'当前预算是 {core["task_state"]["budget"]} 元。')
            elif not tools:
                sources = []
                for item in users[:-1]:
                    val = _budget_amount(item["content"])
                    if val is not None:
                        ref = f"（原话「{item['content']}」，{item['name']}）" if asks_source and item.get("name") else ""
                        sources.append(f"{val} 元{ref}")
                paragraphs.append(f"当前预算是 {sources[-1]}。" if sources else "目前没有可核验的预算记录。")
                if sources and asks_history:
                    paragraphs.append(f"最初预算是 {sources[0]}。")
            else:
                paragraphs.append("目前没有可核验的预算记录。")
        if asked_slot and asks_question and not is_budget:
            slot, labels = asked_slot
            label = labels[0]
            if history:
                paragraphs.append(f"当前{label}是 {describe(latest)}。" if latest else f"当前没有生效的{label}。")
                if asks_history:
                    paragraphs.append(f"最初{label}是 {describe(first)}。")
            elif slot in core.get("task_state", {}):
                paragraphs.append(f'当前{label}是 {core["task_state"][slot]}。')
            elif not tools:
                statements = [
                    (item, value) for item in users[:-1] if (value := _fixture_label_value(item["content"], labels))
                ]
                if statements:
                    def describe_statement(item, value):
                        ref = f"（原话「{item['content']}」，{item['name']}）" if asks_source and item.get("name") else ""
                        return f"{value}{ref}"
                    paragraphs.append(f"当前{label}是 {describe_statement(*statements[-1])}。")
                    if asks_history:
                        paragraphs.append(f"最初{label}是 {describe_statement(*statements[0])}。")
                else:
                    paragraphs.append(f"目前没有可核验的{label}。")
            else:
                paragraphs.append(f"目前没有可核验的{label}。")
        for label in extra_labels:
            item = facts.get(label)
            value = describe(item) if item else core.get("task_state", {}).get(FAKE_FACTS[label])
            paragraphs.append(f"{label}是 {value}。" if value is not None else f"目前没有可核验的{label}。")
        if is_preference and asks_question:
            raw = next((item["content"] for item in reversed(users[:-1]) if "我偏好" in item["content"]), "") if not tools else ""
            value = "；".join(describe(item) for item in profile) or "；".join(map(str, core.get("user_profile", {}).values())) or raw
            paragraphs.append(f"答复偏好是 {value}。" if value else "目前没有可核验的偏好记录。")
            if asks_source and profile and any(item.get("source_turn_id") not in quotes for item in profile):
                paragraphs.append("当前任务无法查阅该偏好的来源原话。")
        system_text = "\n".join(m.get("content", "") for m in messages if m.get("role") == "system")
        clarification_block = ""
        if "[冲突与待澄清提示]" in system_text:
            clarification_block = system_text.split("[冲突与待澄清提示]", 1)[1].strip()
        if clarification_block:
            parsed_items: list[tuple[str, str, str, list[str]]] = []
            cur_kind = ""
            cur_title = ""
            cur_cites: list[str] = []
            for raw_line in clarification_block.splitlines():
                line = raw_line.strip()
                m_head = re.match(r"^\d+\.\s*\[([a-z_]+)/[a-z0-9_]+\]\s*([^：:]+)[：:](.*)$", line)
                if m_head:
                    cur_kind = m_head[1]
                    cur_title = m_head[2].strip()
                    m_cite = re.search(r"来源 turn_id[：:]\s*([^）)]+)", m_head[3])
                    cur_cites = (
                        [tid.strip()[:8] for tid in m_cite[1].split(",") if tid.strip()]
                        if m_cite else []
                    )
                elif line.startswith("建议主动追问：") and cur_title:
                    question = line.split("建议主动追问：", 1)[1].strip()
                    parsed_items.append((cur_kind, cur_title, question, cur_cites))
                    cur_kind, cur_title, cur_cites = "", "", []
            if parsed_items:
                only_missing = all(kind == "missing_prerequisite" for kind, *_ in parsed_items)
                if only_missing:
                    intro = "为了给您更准确的办理建议，请先补充以下信息："
                    body = "\n".join(f"{idx}. {question}" for idx, (_, _, question, _) in enumerate(parsed_items, 1))
                else:
                    intro = "在帮您推进前，发现以下需要优先确认的冲突（可在右侧点击原话编号溯源）："
                    rows = []
                    for idx, (kind, title, question, cites) in enumerate(parsed_items, 1):
                        cite_txt = f"（原话 {' / '.join(cites)}）" if cites else ""
                        if kind == "missing_prerequisite":
                            rows.append(f"{idx}. {question}")
                        else:
                            rows.append(f"{idx}. {title}{cite_txt}：{question}")
                    body = "\n".join(rows)
                paragraphs.append(f"{intro}\n{body}")
        if asks_question and not paragraphs:
            if related:
                paragraphs.append(f"已记录的信息：{describe(related)}。")
            elif re.search(r"航班号|护照号", query):
                paragraphs.append("现有记录没有可核验的航班号或护照号，我无法确认。")
            else:
                paragraphs.append("现有记录没有足够的信息，我无法确认。")
        answer = "".join(paragraphs) or "已收到这条消息。"
        for start in range(0, len(answer), 18):
            yield LLMDelta(text=answer[start:start + 18])
