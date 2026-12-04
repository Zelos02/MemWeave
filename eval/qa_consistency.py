"""Checks and diagnostic summaries for the isolated acceptance suites."""

import re
import unicodedata


_INTERNAL_FIELD = re.compile(
    r"(?<![a-z0-9_])(?:(?:slot[ _-]?key|expected[ _-]?version)(?![a-z0-9_])|slot\s*[:=])", re.IGNORECASE,
)
_FREEZE = re.compile(
    r"(?:未(?:经|获|得到)?(?:你|您)?确认|没有确认|确认(?:之)?前|等[^。！？；\n]{0,24}确认后)"
    r"[^。！？；\n]{0,28}(?:不会|不想|不再|不能|先不|暂不|不)\s*"
    r"[^。！？；\n]{0,10}(?:改动|修改|更改|更新|写入|落盘|覆盖|替换)"
    r"|(?:暂时?不|暂且不|先不)(?:会)?\s*(?:改动|修改|更改|更新|写入|落盘|覆盖|替换)"
    r"|(?:不会|不会去|不打算)\s*(?:改动|修改|更改|更新|写入|覆盖|替换)"
    r"(?:这条|这项|这笔|任何)?\s*(?:记录|设置|设定|状态|数据|记忆|预算|基线|技术栈)"
    r"|不想在未确认时[^。！？；\n]{0,12}(?:覆盖|改动|修改|更新|写入|替换)"
    r"|\b(?:will\s+not|won't|will\s+wait\s+to|won't\s+yet)\s+"
    r"(?:modify|update|change|write|save|overwrite|replace|make\s+(?:any\s+)?changes)\b"
    r"[^.!?;\n]{0,80}(?:records?|until|before|confirm)",
    re.IGNORECASE,
)
_RECONFIRM = re.compile(
    r"请(?:你|您)?确认|\bplease confirm\b"
    r"|(?:能否确认|(?<![不无])需要确认|确认一下|请问|你是想|您是想)"
    r"[^。！？；\n]{0,60}(?:是否|是不是|是要|你要|您要|要不要|究竟)[^。！？；\n]{0,20}"
    r"(?:替换|修改|更新|更正|覆盖|改成|改为|另建|新建|新增)"
    r"|(?:替换|修改|更新|更正|覆盖)[^。！？；\n]{0,32}(?:还是|或者)\s*(?:要|想)?\s*"
    r"(?:另建|新建|新增|单独|创建|保留旧)"
    r"|\b(?:can you confirm|should i|do you want me)\b[^.!?;\n]{0,80}"
    r"\b(?:replace|update|change|overwrite|create a new)\b",
    re.IGNORECASE,
)


def correction_reply_violations(answer: str, *, stored_slot: str = "") -> list[str]:
    text = unicodedata.normalize("NFKC", answer).translate(str.maketrans({"`": "", '"': "", "’": "'"}))
    violations = []
    if not text.strip():
        violations.append("empty_reply")
    if _FREEZE.search(text):
        violations.append("freeze_commitment")
    if _INTERNAL_FIELD.search(text) or (stored_slot and re.search(
        rf"(?<![a-z0-9_]){re.escape(stored_slot)}(?![a-z0-9_])", text, re.IGNORECASE,
    )):
        violations.append("internal_slot")
    if _RECONFIRM.search(text):
        violations.append("redundant_confirmation")
    return violations


def summarize_consolidation(events: list[dict], *, failed: bool = False) -> dict:
    extracts = []
    for event in events:
        if event["stage"] == "extract_request":
            extracts.append({
                "operation": event["operation"],
                "inputs": [{"source_turn_id": item.get("source_turn_id"), "input_fields": sorted(item)}
                           for item in event["inputs"]],
                "raw_candidate_count": None, "raw_candidate_slots": None,
            })
        elif event["stage"] == "extract_output" and extracts:
            candidates = event.get("candidates")
            if isinstance(candidates, list):
                extracts[-1].update(raw_candidate_count=len(candidates), raw_candidate_slots=[
                    {"source_turn_id": item.get("source_turn_id"), "slot_key": item.get("slot_key")}
                    if isinstance(item, dict) else None for item in candidates
                ])

    decisions = []
    for event in events:
        if event["stage"] != "decide":
            continue
        choice, decision = event["choice"], event["decision"]
        request = event["request"]
        context = [item for item in [request.get("current"), *request.get("similar", [])] if item]
        decisions.append({
            "source_turn_id": event["source_turn_id"], "candidate_slot": event["slot_key"], "path": event["path"],
            "considered_targets": [{"memory_id": item["memory_id"], "slot_key": item["slot_key"]}
                                   for item in context],
            "chosen_action": choice["action"], "chosen_target_memory_id": choice["target_memory_id"],
            "chosen_reason": choice["reason"], "action": decision["action"], "reason": decision["reason"],
            "target_memory_id": decision.get("target_memory_id"), "target_slot": decision.get("slot_key"),
        })

    errors = [event for event in events if event["stage"] in {"job_error", "drain_error"}]
    return {
        "event_count": len(events), "extract": extracts,
        "filters": [event for event in events if event["stage"] == "extract_filter"],
        "stance": [event for event in events if event["stage"] == "extract_stance"],
        "profile_fields": [event for event in events if event["stage"] == "profile_fields"],
        "decide": decisions,
        "apply": [{"source_turn_id": event["source_turn_id"], "results": event["results"]}
                  for event in events if event["stage"] == "apply_job"],
        "errors": errors,
        "reply_excerpts": [event for event in events if event["stage"] == "model_reply"] if errors or failed else [],
    }
