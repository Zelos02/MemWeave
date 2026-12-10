"""Two-tier context conflict detection and proactive clarification engine.

Tier 1 (L1): Zero-latency deterministic white-box checks over active task state,
declarative Profile conflict rules, version chains, and missing prerequisites.
Tier 2 (L2): Optional grounded semantic conflict critic (opt-in via config/flag)
that catches implicit cross-turn contradictions with strict turn_id provenance.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from decimal import Decimal
from time import perf_counter
from typing import Sequence

from memweave.core.extractor import cited_numbers
from memweave.core.language import PromptLanguage
from memweave.llm import ConsolidationModel, Message, json_text, label_value
from memweave.profiles import GENERAL, Profile, SlotConflictRule
from memweave.schemas import (
    ClarificationItem,
    ClarificationReport,
    CoreBlock,
    Memory,
    TokenUsage,
)

logger = logging.getLogger(__name__)

CLARIFICATION_MARKER = "[冲突与待澄清提示]"
MAX_MISSING_PREREQUISITES = 2
MAX_SEMANTIC_CONFLICTS = 2
MAX_SEMANTIC_MEMORIES = 18

_EXPLICIT_UPDATE = re.compile(
    r"(?:改为|改成|更正为|调整为|修改为|变更为|换成|改用|更新为|取消|撤销|删除|作废)"
)
_SPEND_CUE = re.compile(r"(?:报销|采购|买|购买|花费|支出|开销|费用|申请|预算需求|总价|预计)")
_CONSULTATION_INTENT = re.compile(
    r"(?:怎么[办走报申请]|如何[办走报申请]|办理流程|需要什么材料|带什么材料|能报销吗|能不能|可以吗|"
    r"帮我[规排安]|怎么安排|排期|下一步|建议|怎么提交|去哪[里儿]?办|哪个窗口|能否|是否符合|可不可以)"
)
_PURE_RECALL_INTENT = re.compile(
    r"(?:之前[的是]|最初[的是]|原来[的是]|历史|原话|来源|turn_id|改过几次|调整过几次|有哪些记录|记了什么)"
)
_AMBIGUOUS_BACKREF = re.compile(
    r"(?:按之前的|按原来的|按原方案|按上次的|沿用之前的|用之前的|照原来的)"
)
_EXPLICIT_VERSION_QUALIFIER = re.compile(r"(?:最初|最新|当前|现在|第一版|最后一版|v\d+)")

_DIRECT_SLOT_SIGNALS: dict[str, re.Pattern[str]] = {
    "applicant_identity": re.compile(r"(?:本科生|研究生|硕士|博士|教职工|老师|教师|辅导员|博士后)"),
    "campus": re.compile(r"(?:唐岛湾|古镇口|青岛校区|东营校区|校区)"),
    "service_type": re.compile(r"(?:报销|学籍|休学|复学|转专业|助学金|奖学金|医保|社保|请假|盖章|证明|退选|选课)"),
    "deadline": re.compile(r"(?:\d{1,2}月\d{1,2}[日号]|周[一二三四五六日天]|下周|本周|明天|后天|\d{4}-\d{1,2}-\d{1,2}|月底|年底)"),
    "project_goal": re.compile(r"(?:目标[是为]|要做|完成.+?(?:原型|系统|报告|论文|平台|功能))"),
}

SEMANTIC_CONFLICT_PROMPT = """你是 MemWeave 的上下文冲突审核器（Tier 2 Semantic Critic）。
给定当前用户输入（current_turn）和该任务下已生效的历史记忆（active_memories，每条含 source_turn_id），请判断是否存在**隐性逻辑、时间、地点、合规或资源矛盾**。
严格规则：
1. 仅报告确实存在矛盾的情况；如果用户在明确修改/更新旧设定（如“预算改为 1500”“改为线上”），不算冲突，返回 {"conflicts":[]}。
2. 普通闲聊、补充新信息或无矛盾提问，返回 {"conflicts":[]}。
3. 每条冲突必须引用至少一个真实存在于 active_memories 中的 source_turn_id，严禁编造或改写 ID。
4. 最多返回 2 条冲突，只输出合法 JSON：
{"conflicts":[{"title":"简短标题","detail":"具体矛盾说明","question":"给用户的简短澄清追问","slot_keys":["..."],"source_turn_ids":["真实turn_id"]}]}"""


def _to_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except Exception:
            return None
    if isinstance(value, str):
        nums = cited_numbers(value)
        if len(nums) == 1:
            return next(iter(nums))
    return None


def _value_text(value: object, content: str = "") -> str:
    parts = []
    if value is not None:
        parts.append(str(value))
    if content:
        parts.append(content)
    return " ".join(parts)


def _matches_any_token(text: str, tokens: Sequence[str]) -> str | None:
    lowered = text.casefold()
    for token in tokens:
        if token and token.casefold() in lowered:
            return token
    return None


def _extract_query_slot_mentions(query: str, profile: Profile) -> dict[str, tuple[object, str]]:
    """Extract lightweight inline slot values from the current user turn before consolidation."""
    mentions: dict[str, tuple[object, str]] = {}
    label_map: dict[str, list[str]] = defaultdict(list)
    for slot in profile.recommended_slots:
        label_map[slot].append(slot)
    for slot, aliases in profile.slot_aliases.items():
        label_map[slot].extend(aliases)

    numeric_set = set(profile.numeric_slots)
    for slot, labels in label_map.items():
        for label in labels:
            val = label_value(query, label)
            if val is None:
                continue
            if slot in numeric_set:
                num = _to_decimal(val)
                if num is not None:
                    mentions[slot] = (num, val)
                    break
            else:
                mentions[slot] = (val, val)
                break
    return mentions


def _collect_active_slot_state(
    profile: Profile,
    active_memories: Sequence[Memory],
    blocks: Sequence[CoreBlock],
) -> dict[str, tuple[object, str | None, str]]:
    """Build canonical_slot -> (value, source_turn_id, content) from active memories and core blocks."""
    state: dict[str, tuple[object, str | None, str, int]] = {}
    for mem in active_memories:
        if mem.status != "active" or not mem.slot_key:
            continue
        canonical = profile.canonical_slot(mem.slot_key)
        prev = state.get(canonical)
        if prev is None or mem.source_turn_seq >= prev[3]:
            val = mem.value if mem.value is not None else mem.content
            state[canonical] = (val, mem.source_turn_id, mem.content, mem.source_turn_seq)

    result: dict[str, tuple[object, str | None, str]] = {
        slot: (val, tid, content) for slot, (val, tid, content, _) in state.items()
    }
    for block in blocks:
        if block.block_type != "task_state":
            continue
        for raw_key, val in block.content_json.items():
            canonical = profile.canonical_slot(raw_key)
            if canonical not in result and val is not None:
                result[canonical] = (val, None, f"{raw_key}: {val}")
    return result


def _check_slot_conflict_rule(
    rule: SlotConflictRule,
    query: str,
    active_state: dict[str, tuple[object, str | None, str]],
    query_mentions: dict[str, tuple[object, str]],
    current_turn_id: str | None,
) -> ClarificationItem | None:
    def operand(slot: str) -> tuple[object, str | None, str]:
        mention = query_mentions.get(slot)
        if mention is not None:
            value, content = mention
            return value, current_turn_id, content
        return active_state.get(slot, (None, None, ""))

    value_a, source_a, content_a = operand(rule.slot_a)
    value_b, source_b, content_b = operand(rule.slot_b)

    if rule.kind == "numeric_exceeds":
        val_a = _to_decimal(value_a)
        val_b = _to_decimal(value_b)
        if val_a is None or val_b is None or val_a <= val_b:
            return None
        detail = (
            f"{rule.detail}（当前检测值：{val_a.normalize():f} > 上限：{val_b.normalize():f}）"
            if rule.detail
            else f"{rule.slot_a}={val_a.normalize():f} 超出 {rule.slot_b}={val_b.normalize():f}"
        )
    elif rule.kind == "incompatible_values":
        hit_a = _matches_any_token(_value_text(value_a, content_a), rule.values_a)
        hit_b = _matches_any_token(_value_text(value_b, content_b), rule.values_b)

        # Also check when current query asserts/proposes one side against an active stored opposite side
        # (unless the query is explicitly updating the stored slot itself).
        if not hit_a and hit_b and not _EXPLICIT_UPDATE.search(query):
            hit_a = _matches_any_token(query, rule.values_a)
            source_a = current_turn_id
        elif not hit_b and hit_a and not _EXPLICIT_UPDATE.search(query):
            hit_b = _matches_any_token(query, rule.values_b)
            source_b = current_turn_id

        if not (hit_a and hit_b):
            return None
        detail = (
            f"{rule.detail}（命中互斥条件：「{hit_a}」与「{hit_b}」）"
            if rule.detail
            else f"命中互斥条件：「{hit_a}」与「{hit_b}」"
        )
    else:
        return None

    return ClarificationItem(
        kind="slot_conflict",
        severity="high",
        detector="l1_rules",
        title=rule.title,
        detail=detail,
        question=rule.question,
        slot_keys=[rule.slot_a, rule.slot_b],
        source_turn_ids=list(dict.fromkeys(tid for tid in (source_a, source_b) if tid)),
    )


def _check_inline_budget_conflict(
    query: str,
    active_state: dict[str, tuple[object, str | None, str]],
    query_mentions: dict[str, tuple[object, str]],
    already_flagged_slots: set[str],
    current_turn_id: str | None,
) -> ClarificationItem | None:
    """Catch implicit spending proposals exceeding active budget without explicit slot labels."""
    if not query or _EXPLICIT_UPDATE.search(query) or not _SPEND_CUE.search(query):
        return None
    budget_slot = next((key for key in ("budget_limit", "budget") if key in active_state), None)
    if budget_slot is None or budget_slot in already_flagged_slots or budget_slot in query_mentions:
        return None
    budget_val = _to_decimal(active_state[budget_slot][0])
    if budget_val is None or budget_val <= 0:
        return None
    # Strip date-like numbers before inspecting monetary amounts
    cleaned = re.sub(r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}[日号]?)?", " ", query)
    cleaned = re.sub(r"\d{1,2}月\d{1,2}[日号]?", " ", cleaned)
    amounts = [num for num in cited_numbers(cleaned) if num > budget_val]
    if not amounts:
        return None
    proposed = max(amounts)
    tid = active_state[budget_slot][1]
    return ClarificationItem(
        kind="value_conflict",
        severity="high",
        detector="l1_rules",
        title="拟支出/报销金额超出已生效预算上限",
        detail=f"本轮提及金额 {proposed.normalize():f} 元，高于当前生效的预算上限 {budget_val.normalize():f} 元。",
        question=(
            f"当前生效的预算上限为 {budget_val.normalize():f} 元，本轮提到的 {proposed.normalize():f} 元已超出预算。"
            "请问是要先调整预算上限，还是将支出控制在预算内？"
        ),
        slot_keys=[budget_slot],
        source_turn_ids=list(dict.fromkeys(source for source in (current_turn_id, tid) if source)),
    )


def _check_version_ambiguity(
    query: str,
    profile: Profile,
    history_memories: Sequence[Memory] | None,
) -> ClarificationItem | None:
    if not query or not history_memories:
        return None
    if not _AMBIGUOUS_BACKREF.search(query) or _EXPLICIT_VERSION_QUALIFIER.search(query):
        return None
    by_slot: dict[str, list[Memory]] = defaultdict(list)
    for mem in history_memories:
        if mem.slot_key:
            by_slot[profile.canonical_slot(mem.slot_key)].append(mem)
    multi = []
    for slot, rows in by_slot.items():
        ordered = sorted(rows, key=lambda m: (m.version, m.source_turn_seq))
        distinct_vals = {json_text(m.value if m.value is not None else m.content) for m in ordered}
        if len(ordered) >= 2 and len(distinct_vals) >= 2:
            # Prefer slots referenced in query
            aliases = [slot, *profile.slot_aliases.get(slot, ())]
            hit = any(alias in query for alias in aliases)
            multi.append((hit, slot, ordered))
    if not multi:
        return None
    multi.sort(key=lambda item: (item[0], len(item[2])), reverse=True)
    _, slot, ordered = multi[0]
    first, latest = ordered[0], ordered[-1]
    turn_ids = list(dict.fromkeys(m.source_turn_id for m in (first, latest) if m.source_turn_id))
    first_val = first.value if first.value is not None else first.content
    latest_val = latest.value if latest.value is not None else latest.content
    return ClarificationItem(
        kind="version_ambiguity",
        severity="medium",
        detector="l1_rules",
        title="历史版本指代存在歧义",
        detail=f"该条件经历过 {len(ordered)} 个版本（最初：{first_val} -> 当前生效：{latest_val}）。",
        question=f"该条件已有过变更（从「{first_val}」更新为当前生效的「{latest_val}」），请问您希望继续按当前最新值执行，还是恢复为最初版本？",
        slot_keys=[slot],
        source_turn_ids=turn_ids,
    )


def _check_missing_prerequisites(
    query: str,
    profile: Profile,
    active_state: dict[str, tuple[object, str | None, str]],
    query_mentions: dict[str, tuple[object, str]],
) -> list[ClarificationItem]:
    if not query or not profile.required_slots:
        return []
    if _PURE_RECALL_INTENT.search(query) and not _CONSULTATION_INTENT.search(query):
        return []
    if not _CONSULTATION_INTENT.search(query):
        return []
    missing: list[ClarificationItem] = []
    for slot, prompt_q in profile.required_slots.items():
        canonical = profile.canonical_slot(slot)
        if canonical in active_state or canonical in query_mentions:
            continue
        signal = _DIRECT_SLOT_SIGNALS.get(canonical)
        if signal is not None and signal.search(query):
            continue
        raw_label = profile.recommended_slots.get(canonical, canonical)
        short_label = raw_label.split("（", 1)[0].split("(", 1)[0].strip() or canonical
        missing.append(ClarificationItem(
            kind="missing_prerequisite",
            severity="medium",
            detector="l1_rules",
            title=f"缺少前置条件：{short_label}",
            detail=f"尚未明确「{short_label}」，不同口径对应的流程或约束可能不同。",
            question=prompt_q,
            slot_keys=[canonical],
            source_turn_ids=[],
        ))
        if len(missing) >= MAX_MISSING_PREREQUISITES:
            break
    return missing


def detect_l1_clarifications(
    query: str,
    profile: Profile,
    active_memories: Sequence[Memory],
    blocks: Sequence[CoreBlock],
    *,
    history_memories: Sequence[Memory] | None = None,
    include_missing_prerequisites: bool = True,
    current_turn_id: str | None = None,
) -> list[ClarificationItem]:
    """Run Tier-1 deterministic white-box conflict, ambiguity, and prerequisite checks."""
    active_state = _collect_active_slot_state(profile, active_memories, blocks)
    query_mentions = _extract_query_slot_mentions(query, profile)
    items: list[ClarificationItem] = []
    flagged_slots: set[str] = set()

    for rule in profile.slot_conflicts:
        item = _check_slot_conflict_rule(rule, query, active_state, query_mentions, current_turn_id)
        if item is not None:
            items.append(item)
            flagged_slots.update(item.slot_keys)

    inline_budget = _check_inline_budget_conflict(query, active_state, query_mentions, flagged_slots, current_turn_id)
    if inline_budget is not None:
        items.append(inline_budget)
        flagged_slots.update(inline_budget.slot_keys)

    ambiguity = _check_version_ambiguity(query, profile, history_memories)
    if ambiguity is not None:
        items.append(ambiguity)

    if include_missing_prerequisites:
        items.extend(_check_missing_prerequisites(query, profile, active_state, query_mentions))

    return items


class SemanticConflictCritic:
    """Tier-2 optional LLM semantic conflict critic with strict turn_id grounding."""

    def __init__(self, model: ConsolidationModel):
        self.model = model

    async def detect(
        self,
        query: str,
        profile: Profile,
        active_memories: Sequence[Memory],
    ) -> tuple[list[ClarificationItem], TokenUsage | None, float]:
        started = perf_counter()
        active_list = [m for m in active_memories if m.status == "active"][:MAX_SEMANTIC_MEMORIES]
        if not active_list or len(query.strip()) < 6:
            return [], None, 0.0
        valid_turn_ids = {m.source_turn_id for m in active_list if m.source_turn_id}
        payload = {
            "profile": {"id": profile.id, "label": profile.label},
            "current_turn": query[:1500],
            "active_memories": [
                {
                    "slot_key": m.slot_key,
                    "memory_type": m.memory_type,
                    "content": m.content[:300],
                    "value": m.value,
                    "source_turn_id": m.source_turn_id,
                }
                for m in active_list
            ],
        }
        messages: list[Message] = [
            {"role": "system", "content": SEMANTIC_CONFLICT_PROMPT},
            {"role": "user", "content": json_text(payload)},
        ]
        try:
            reply = await self.model.complete(messages, operation="detect_semantic_conflicts")
        except Exception:
            logger.warning("Tier-2 semantic conflict critic failed; falling back to L1 only", exc_info=True)
            return [], None, (perf_counter() - started) * 1000

        elapsed_ms = (perf_counter() - started) * 1000
        raw_text = reply.text.strip()
        if raw_text.startswith("```") and raw_text.endswith("```"):
            raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE)
        try:
            parsed = json.loads(raw_text)
        except Exception:
            return [], reply.usage, elapsed_ms

        items: list[ClarificationItem] = []
        raw_conflicts = parsed.get("conflicts") if isinstance(parsed, dict) else None
        if not isinstance(raw_conflicts, list):
            return [], reply.usage, elapsed_ms

        for entry in raw_conflicts[:MAX_SEMANTIC_CONFLICTS]:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "").strip()[:160]
            detail = str(entry.get("detail") or "").strip()[:600]
            question = str(entry.get("question") or "").strip()[:400]
            if not title or not question:
                continue
            raw_tids = entry.get("source_turn_ids")
            grounded_tids = (
                list(dict.fromkeys(tid for tid in raw_tids if isinstance(tid, str) and tid in valid_turn_ids))
                if isinstance(raw_tids, list) else []
            )
            if not grounded_tids:
                # Strict provenance gate: reject ungrounded LLM conflict claims.
                continue
            raw_slots = entry.get("slot_keys")
            slots = [s for s in raw_slots if isinstance(s, str) and s.strip()] if isinstance(raw_slots, list) else []
            items.append(ClarificationItem(
                kind="semantic_conflict",
                severity="high",
                detector="l2_semantic",
                title=title,
                detail=detail,
                question=question,
                slot_keys=slots,
                source_turn_ids=grounded_tids,
            ))
        return items, reply.usage, elapsed_ms


class ClarificationEngine:
    """Orchestrates fast L1 deterministic checks and optional L2 semantic conflict audit."""

    def __init__(self, semantic_critic: SemanticConflictCritic | None = None):
        self.semantic_critic = semantic_critic

    async def analyze(
        self,
        query: str,
        profile: Profile,
        active_memories: Sequence[Memory],
        blocks: Sequence[CoreBlock],
        *,
        history_memories: Sequence[Memory] | None = None,
        enable_semantic: bool = False,
        include_missing_prerequisites: bool = True,
        current_turn_id: str | None = None,
    ) -> ClarificationReport:
        l1_items = detect_l1_clarifications(
            query,
            profile,
            active_memories,
            blocks,
            history_memories=history_memories,
            include_missing_prerequisites=include_missing_prerequisites,
            current_turn_id=current_turn_id,
        )
        tiers: list[str] = ["l1_rules"]
        items = list(l1_items)
        has_hard_conflict = any(item.kind in {"slot_conflict", "value_conflict"} for item in l1_items)

        semantic_checked = False
        semantic_latency_ms: float | None = None
        semantic_usage: TokenUsage | None = None
        if enable_semantic and self.semantic_critic is not None and not has_hard_conflict and active_memories:
            semantic_checked = True
            l2_items, semantic_usage, semantic_latency_ms = await self.semantic_critic.detect(
                query, profile, active_memories,
            )
            if l2_items:
                tiers.append("l2_semantic")
                items.extend(l2_items)

        return ClarificationReport(
            triggered=bool(items),
            detector_tiers=tiers,  # type: ignore[arg-type]
            items=items,
            semantic_checked=semantic_checked,
            semantic_latency_ms=round(semantic_latency_ms, 2) if semantic_latency_ms is not None else None,
            semantic_usage=semantic_usage,
        )


def format_clarification_guidance(report: ClarificationReport, language: PromptLanguage = "zh") -> str:
    """Format compact, grounded prompt instructions when conflicts or gaps are detected."""
    if not report.triggered or not report.items:
        return ""
    lines: list[str] = []
    if language == "en":
        lines.append(f"{CLARIFICATION_MARKER} Detected context conflicts or missing prerequisites:")
        for idx, item in enumerate(report.items, 1):
            cites = f" [turns: {', '.join(item.source_turn_ids)}]" if item.source_turn_ids else ""
            lines.append(f"{idx}. [{item.kind}/{item.detector}] {item.title}: {item.detail}{cites}")
            lines.append(f"   Suggested clarification question: {item.question}")
        lines.append(
            "Respond concisely in natural language: state each conflict or gap in 1-2 sentences with short turn_id "
            "citations, then ask the user to confirm. Never output internal tags like [slot_conflict/l1_rules] or raw slot_key names."
        )
    else:
        lines.append(f"{CLARIFICATION_MARKER} 检测到以下上下文冲突、版本歧义或前置条件缺口：")
        for idx, item in enumerate(report.items, 1):
            cites = f"（来源 turn_id：{', '.join(item.source_turn_ids)}）" if item.source_turn_ids else ""
            lines.append(f"{idx}. [{item.kind}/{item.detector}] {item.title}：{item.detail}{cites}")
            lines.append(f"   建议主动追问：{item.question}")
        lines.append(
            "请用自然、简洁的中文直接向用户说明并追问确认：每条合并为 1–2 句，必要时附上简短原话编号（turn_id 前 8 位即可），"
            "严禁在回复中输出 [slot_conflict/l1_rules]、[missing_prerequisite] 等内部标签、重复套话或英文 slot_key。"
        )
    return "\n".join(lines)


def build_version_chains(
    history_memories: Sequence[Memory],
    profile: Profile = GENERAL,
) -> list[dict]:
    """Summarize slots that evolved across multiple versions for context-relation inspection."""
    grouped: dict[str, list[Memory]] = defaultdict(list)
    for mem in history_memories:
        if mem.slot_key:
            grouped[profile.canonical_slot(mem.slot_key)].append(mem)
    chains: list[dict] = []
    for slot, rows in sorted(grouped.items()):
        ordered = sorted(rows, key=lambda m: (m.version, m.source_turn_seq))
        if len(ordered) < 2:
            continue
        chains.append({
            "slot_key": slot,
            "label": profile.recommended_slots.get(slot, slot),
            "version_count": len(ordered),
            "current_value": ordered[-1].value if ordered[-1].status == "active" else None,
            "current_status": ordered[-1].status,
            "versions": [
                {
                    "version": m.version,
                    "status": m.status,
                    "value": m.value,
                    "content": m.content,
                    "source_turn_id": m.source_turn_id,
                    "source_turn_seq": m.source_turn_seq,
                }
                for m in ordered
            ],
        })
    return chains
