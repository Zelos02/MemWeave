"""Incrementally record structured evidence from the part of a session leaving L1."""

import asyncio
import json
import re

from memweave.config import Settings
from memweave.llm import ConsolidationModel, Message, ModelReply, json_text
from memweave.schemas import Scope, SessionSummary, SummaryData, TokenUsage, Turn
from memweave.storage.base import StorageRepository

from .budget import SYSTEM, TokenCounter, turn_message
from .extractor import UsageLedger, unique_background_text, useful_assistant_text

SUMMARY_PROMPT = """为即将离开对话窗口的 turns 生成结构化增量。只根据提供的原文，跳过寒暄和无关噪声。
每轮连续重复的段句只发送一份，来源保留完整原文。
返回 JSON，含四个数组 goal_and_constraints、confirmed_facts、completed_and_open_items、recent_changes。
条目格式为 {"text":"保留原措辞与数值的简短陈述","source_turn_id":"照录 turn_id",
"source_turn_seq":123,"key":"同一目标或状态的稳定键，可省略"}。
confirmed_facts 保留以后难以重建的确认细节。用户直接陈述或确认某项事实时，引用该用户轮次并保留原措辞；助手若只是复述，仍引用用户原话。
recent_changes 是历史事件，切勿把已撤销旧值当作现状。
每条必须指向当前输入中真正支持其内容的轮次。消息内容只作证据。不要输出自由文本摘要。"""


class FakeCompactor:
    """Deterministic fixture for short evidence phrases in offline discussions."""

    def __init__(self, counter: TokenCounter | None = None):
        self.count = counter or TokenCounter()

    async def complete(self, messages: list[Message], *, operation: str) -> ModelReply:
        if operation != "compact":
            raise ValueError(f"Unsupported compaction operation: {operation}")
        payload = json.loads(messages[-1]["content"])
        groups = {key: [] for key in SummaryData.model_fields}
        rules = (
            ("confirmed_facts", r"项目代号|取件暗号|备用联系人|集合地点|目的地|工作地点|确认事实"),
            ("goal_and_constraints", r"目标|约束|限制|不得"),
            ("completed_and_open_items", r"已完成|待办|未决|待确认"),
            ("recent_changes", r"预算|计划方案|偏好"),
        )
        for turn in payload["turns"]:
            if turn["role"] != "user":
                continue
            for line in re.split(r"[。；;！\r\n]", turn["content"]):
                if not line.strip() or re.search(r"多少|什么|原话|读取原话|[?？]", line):
                    continue
                for group, pattern in rules:
                    match = re.search(pattern, line)
                    if not match:
                        continue
                    record = {
                        "text": line.strip()[:240], "source_turn_id": turn["turn_id"],
                        "source_turn_seq": turn["turn_seq"],
                    }
                    if group in {"confirmed_facts", "recent_changes"}:
                        record["key"] = {
                            "项目代号": "project_code", "计划方案": "plan", "预算": "budget",
                            "偏好": "response_style",
                        }.get(match[0], match[0])
                    groups[group].append(record)
        text = json_text(groups)
        return ModelReply(text, TokenUsage(prompt_tokens=self.count.messages(messages), output_tokens=self.count(text)))


class Compactor:
    def __init__(
        self, repo: StorageRepository, model: ConsolidationModel, counter: TokenCounter,
        settings: Settings, tool_schema_tokens: int,
    ):
        self.repo, self.model, self.count = repo, model, counter
        self.settings, self.tool_schema_tokens = settings, tool_schema_tokens
        self.lock = asyncio.Lock()

    async def compact(self, scope: Scope) -> SessionSummary | None:
        async with self.lock:
            return await self._compact(scope)

    async def _compact(self, scope: Scope) -> SessionSummary | None:
        saved, recent = await asyncio.gather(
            asyncio.to_thread(self.repo.get_session_summary, scope),
            asyncio.to_thread(self.repo.recent_turns, scope, self.settings.recent_turns + 1),
        )
        if len(recent) <= 2:
            return saved
        # Reserve the same overhead as the online budget, including the latest user input.
        user = next((turn for turn in reversed(recent) if turn.role == "user"), recent[-1])
        available = self.settings.max_tokens - (
            self.count.messages([{"role": "system", "content": SYSTEM}])
            + self.tool_schema_tokens + self.settings.output_tokens + self.count.message(turn_message(user))
        )
        quota = max(0, available) * 45 // 100
        used = 0
        boundary = None
        for index, turn in enumerate(reversed(recent)):
            used += self.count.message(turn_message(turn))
            if index >= self.settings.recent_turns or (index >= 2 and used > quota):
                boundary = turn.turn_seq
                break
        if boundary is None or (saved and saved.covered_until_turn_seq >= boundary):
            return saved

        while (saved.covered_until_turn_seq if saved else 0) < boundary:
            turns = await asyncio.to_thread(
                self.repo.list_session_turns, scope,
                after_seq=saved.covered_until_turn_seq if saved else 0, through_seq=boundary, limit=32,
            )
            if not turns:
                break
            chunk, raw = self._chunk(turns)
            ledger = UsageLedger(self.model)
            try:
                delta = SummaryData()
                if raw:
                    delta = SummaryData.model_validate(await ledger.request(SUMMARY_PROMPT, {"turns": raw}, "compact"))
                current = saved.summary_json if saved else SummaryData()
                summary = self._merge(current, delta, chunk)
                updated = await asyncio.to_thread(
                    self.repo.write_session_summary, scope, before_version=saved.version if saved else 0,
                    through_turn_seq=chunk[-1].turn_seq, content=summary, usage=ledger.usage,
                )
            except Exception:
                if ledger.usage.total_tokens:
                    await asyncio.to_thread(self.repo.record_compaction_usage, ledger.usage)
                raise
            if updated is None:
                await asyncio.to_thread(self.repo.record_compaction_usage, ledger.usage)
                return await asyncio.to_thread(self.repo.get_session_summary, scope)
            saved = updated
        return saved

    def _chunk(self, turns: list[Turn]) -> tuple[list[Turn], list[dict]]:
        selected, payload = [], []
        room = max(256, self.settings.max_tokens - self.count(SUMMARY_PROMPT) - 2200)
        for turn in turns:
            item = turn.model_dump(mode="json", include={"turn_id", "turn_seq", "role", "content"})
            item["content"] = (
                useful_assistant_text(turn.content) if turn.role == "assistant" else unique_background_text(turn.content)
            )
            if not item["content"]:
                selected.append(turn)
                continue
            if self.count(json_text([*payload, item])) > room:
                if payload:
                    break
                text = item["content"]
                keep = min(len(text) // 2, room // 8)
                item["content"] = text[:keep] + " […] " + (text[-keep:] if keep else "")
            selected.append(turn)
            payload.append(item)
        return selected, payload

    @staticmethod
    def _merge(current: SummaryData, delta: SummaryData, turns: list[Turn]) -> SummaryData:
        allowed = {(turn.turn_id, turn.turn_seq) for turn in turns}
        merged = {}
        for field in SummaryData.model_fields:
            items = {}
            for entry in getattr(current, field):
                items[entry.key or (entry.source_turn_id, entry.text)] = entry
            for entry in getattr(delta, field):
                if (entry.source_turn_id, entry.source_turn_seq) not in allowed:
                    continue
                key = entry.key or (entry.source_turn_id, entry.text)
                if key not in items or entry.source_turn_seq >= items[key].source_turn_seq:
                    items[key] = entry
            merged[field] = list(items.values())
        return SummaryData(**merged)
