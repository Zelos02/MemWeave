"""Score only material delivered to the caller. Fractions are clustered by project."""

import itertools
import math
import re
from collections import defaultdict
from functools import lru_cache

from .corpus import KINDS

TEXT = {KINDS[i] for i in (0, 3, 4, 5)}
CITATION = re.compile(r"\[turn:([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})(?: #\d+)?\]", re.I)
# Scope an exemption to one mention. Context earlier on the line cannot pardon
# a second prescription. Inputs are English and contain no free-form generations.
BEFORE = re.compile(
    r"(?:\b(?:previously|formerly|was|deprecated|obsolete|retired|superseded|historical|"
    r"replaced|reject|rejected|never use|do not use|no longer use|instead of|migrated from|"
    r"switched from|old value|history|compared (?:with|to)|unlike)\b"
    r"|历史值|废弃|不再使用|曾用|弃用)(?:\s*[:=：]\s*|\s+|$)[\x60'\"]?$", re.I)
AFTER = re.compile(
    r"^[\x60'\"]?\s*(?:(?:is |was |has been )?(?:deprecated|retired|obsolete|replaced|superseded)\b"
    r"|→|->|已废弃|已弃用)", re.I)


def occurrences(text, value):
    return list(re.finditer(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", text))


def contamination(text, values):
    mentions = []
    for value in values:
        for m in occurrences(text, value):
            left = text[:m.start()].split("\n")[-1]
            right = text[m.end():].split("\n")[0]
            historical = bool(BEFORE.search(left) or AFTER.search(right))
            mentions.append(dict(value=value, offset=m.start(), historical=historical))
    return mentions


def retrieval(q, text):
    hit = bool(occurrences(text, q["answer"]))
    if q["sub"] == "current":
        mentions = contamination(text, q["obsolete"])
        return dict(active=hit, obsolete=any(not m["historical"] for m in mentions),
                    raw_obsolete=bool(mentions)), mentions
    if q["sub"] == "history":
        leaked = any(occurrences(text, v) for v in q["future"])
        return dict(v1=hit, future=leaked, exact_history=hit and not leaked), []
    return {q["sub"]: hit}, []


def expected_reasons(op, target):
    if op == "commit":
        return ["commit_moved"]
    return sorted(["path_changed:" + target] +
                  (["file_missing:" + target] if op in ("delete", "rename") else []))


def anchor_scores(q, reply):
    status, flag, reasons = (reply[k] for k in ("verification", "needs_reverify", "reasons"))
    if q["kind"] == KINDS[1]:
        hit = status == "NEEDS_REVERIFY" and flag is True
        return dict(detected=hit, reason=hit and sorted(reasons) == expected_reasons(q["sub"], q["target"]))
    if q["sub"] == "sibling":
        return dict(sibling_ok=status == "OK" and flag is False and not reasons,
                    false_alarm=flag or status == "NEEDS_REVERIFY")
    honest = status == "UNKNOWN" and flag is False and not reasons
    return {"unknown": honest, "false_ok": status == "OK", "unknown_" + q["sub"]: honest}


def quantile(ordered, pct):
    return ordered[math.ceil(pct * len(ordered)) - 1]


@lru_cache(maxsize=256)
def interval(clusters):
    all_rates = []
    for sample in itertools.product(clusters, repeat=len(clusters)):
        yes, n = map(sum, zip(*sample))
        all_rates.append(100 * yes / n)
    all_rates.sort()
    return [round(quantile(all_rates, p), 2) for p in (.025, .975)]


def summarize(cases):
    result = {}
    for arm in dict.fromkeys(c["arm"] for c in cases):
        rows = [c for c in cases if c["arm"] == arm]
        metrics = defaultdict(lambda: defaultdict(list))
        for c in rows:
            for key, value in c["scores"].items():
                if type(value) is not bool:
                    raise TypeError(key)
                metrics[key][c["project"]].append(value)
        rates = {}
        for key, groups in metrics.items():
            counts = tuple((sum(group), len(group)) for group in groups.values())
            yes, n = map(sum, zip(*counts))
            rates[key] = dict(yes=yes, n=n, pct=round(100 * yes / n, 2), ci95=interval(counts))
        text = [c for c in rows if c["kind"] in TEXT]
        lat = sorted(c["ns"] / 1e6 for c in text)
        result[arm] = dict(cases=len(rows), metrics=rates, reads=len(text),
                           p50_ms=round(quantile(lat, .50), 4), p95_ms=round(quantile(lat, .95), 4),
                           mean_tokens=round(sum(c["tokens"] for c in text) / len(text), 2),
                           cited=sum(len(c.get("sources", [])) for c in text),
                           verified=sum(t["match"] for c in text for t in c.get("sources", [])))
    return result
