"""Second-pass MCP formatting. No parsing or rewriting of text supplied by a user."""
import re

from memweave.core.local_evidence import CHRONO_HINT, DATE_HINT, chronological_key, query_window, record_day
from memweave.schemas import Memory, Turn


def date_tag(turn):
    day = record_day(getattr(turn, "created_at", None))
    return f"[date={day}]" if day else ""


def render_pairs(sections, section_index, lines, items, kept, budget, count, *, dates=False):
    """Operate on the exact first-pass survivors, with all other sections already charged."""
    original = "\n\n".join(sections)
    if not kept:
        return original
    header = "## Grounded Evidence (L3)\n"
    primary = [lines[i] for i in kept]
    if sections[section_index] != (header + "\n".join(primary)).rstrip():
        # A clipped first record has no room for a full paired quotation.
        return original
    seen = set()
    neighbors = []
    days = set()
    for n, idx in enumerate(kept):
        item, attached = items[idx]
        if dates:
            displayed = attached[:1] if isinstance(item, Turn) else attached
            days.update(tag for t in displayed if (tag := date_tag(t)))
        if isinstance(item, Turn):
            tid, seq = item.turn_id, item.turn_seq
            if len(attached) == 2:
                neighbors.append((n, item, attached[1]))
        elif isinstance(item, Memory):
            tid, seq = item.source_turn_id, item.source_turn_seq
        else:
            seen.update(t.turn_id for t in attached)
            continue
        seen.add(tid)
        suffix = f" [turn:{tid} #{seq}]"
        if not dates and attached and primary[n].endswith(suffix):
            primary[n] = primary[n][:-len(suffix)] + f" [turn:{tid}]"

    def assemble(extra_day=""):
        parts = sections.copy()
        hint = DATE_HINT + "\n" if len(days | ({extra_day} if extra_day else set())) > 1 else ""
        parts[section_index] = (header + hint + "\n".join(primary)).rstrip()
        return "\n\n".join(parts)

    result = assemble()
    if count(result) > budget:
        return original
    for n, anchor, pair in neighbors:
        if pair.turn_id in seen:
            continue
        tag = date_tag(pair) if dates else ""
        extra = f"- {tag}[{pair.role}] {pair.content} [turn:{pair.turn_id}]"
        before = primary[n]
        primary[n] = (extra + "\n" + before if pair.turn_seq < anchor.turn_seq else before + "\n" + extra)
        candidate = assemble(tag)
        if count(candidate) <= budget:
            result = candidate
            seen.add(pair.turn_id)
            if tag:
                days.add(tag)
        else:
            primary[n] = before
    return result


def sequence_tag(turn, dates):
    day = record_day(turn.created_at) if dates else None
    return f"[date={day}, step {turn.turn_seq}]" if day else f"[step {turn.turn_seq}]"


def protected_section(sections, lines, items, query, budget, count, *, dates=False, chrono_order=False,
                      elastic=True, protect=True, priority_count=None, packed_ids=None, diagnostics=None,
                      context=None, protect_primary=False):
    """Allocate in rank order. Cost the exact final ordering, including group boundaries."""
    header = "## Grounded Evidence (L3)\n"
    scales = (100, 80, 64, 50, 40, 32, 25, 20, 15, 10, 5, 0)
    groups = []
    seen = set()
    reverse = {}
    cutoff = len(items) if priority_count is None else priority_count
    for i, (item, linked) in enumerate(items):
        if isinstance(item, Turn) and item.turn_id in seen:
            continue
        linked = [t for t in linked if t.turn_id not in seen]
        if protect and isinstance(item, Turn):
            from .source import is_assistant_turn

            if not is_assistant_turn(item):
                reverse[i] = [t for t in linked if is_assistant_turn(t) and t.turn_seq > item.turn_seq]
                linked = [item]
        ordered = sorted(linked, key=lambda t: t.turn_seq)
        key = (chronological_key(ordered[0].created_at, ordered[0].turn_seq) if ordered
               else chronological_key(None, getattr(item, "source_turn_seq", 0) or 0))
        groups.append((i, key, ordered))
        seen.update(t.turn_id for t in ordered)

    def assemble(units, excerpts):
        records = [t for _, _, turns in units for t in turns]
        hint = ""
        if chrono_order:
            units = sorted(units, key=lambda g: g[1])
            if len({t.turn_seq for t in records}) > 1:
                hint = CHRONO_HINT + "\n"
        elif dates and len({date_tag(t) for t in records if date_tag(t)}) > 1:
            hint = DATE_HINT + "\n"
        output = []
        for i, _, turns in units:
            if not isinstance(items[i][0], Turn):
                output.append(lines[i])
                continue
            for t in turns:
                tag = sequence_tag(t, dates) if chrono_order else date_tag(t) if dates else ""
                output.append(f"- {tag}[{t.role}] {excerpts[t.turn_id]} [turn:{t.turn_id}]")
        return header + hint + "\n".join(output) if output else ""

    # cl100k splits after a newline before a non-space list marker. Share unchanged
    # records only within this request. Arbitrary user counters still see whole packets.
    from .budget import TokenCounter

    token_cache, hit_cache = {}, {}
    split_cost = (type(count) is TokenCounter and getattr(count.encoding, "name", None) == "cl100k_base")

    def cost(text):
        packet = "\n\n".join([*sections, text])
        if not split_cost:
            return count(packet)
        total = 0
        for piece in re.split(r"(?<=\n)(?=- \[)", packet):
            if piece not in token_cache:
                token_cache[piece] = count(piece)
            total += token_cache[piece]
        return total

    def window(content, query, cap):
        return query_window(content, query, cap, hit_cache=hit_cache)

    def excerpts_at(scale):
        return {
            t.turn_id: window(t.content, query, max(32, (600 if t.role == "assistant" else 760) * scale // 100))
            for i, _, turns in groups if isinstance(items[i][0], Turn) for t in turns
        }

    if not protect:
        # Chronology alone must not enable elastic packing or prioritize a neighbor over a primary.
        excerpts = {t.turn_id: t.content for _, _, turns in groups for t in turns}
        kept = []
        selected = []
        for i, key, turns in groups:
            item = items[i][0]
            unit = (i, key, [item] if isinstance(item, Turn) else turns)
            if cost(assemble([*selected, unit], excerpts)) > budget:
                if not selected and isinstance(item, Turn):
                    for scale in scales:
                        excerpts = excerpts_at(scale)
                        if cost(assemble([unit], excerpts)) <= budget:
                            return assemble([unit], excerpts), [i]
                break
            selected.append(unit)
            kept.append(i)
        for pos, unit in enumerate(groups[:len(kept)]):
            trial = selected.copy()
            trial[pos] = unit
            if cost(assemble(trial, excerpts)) <= budget:
                selected = trial
        return assemble(selected, excerpts), kept

    # A fill or optional forward neighbor never participates in tier-one scaling.
    first = [g for g in groups if g[0] < cutoff]
    selected = first.copy()
    for scale in scales:
        excerpts = excerpts_at(scale)
        if cost(assemble(first, excerpts)) <= budget:
            break
    else:
        selected = []
        for group in first:
            if cost(assemble([*selected, group], excerpts)) > budget:
                break
            selected.append(group)

    def expand(units):
        expanded = 0
        text = assemble(selected, excerpts)
        if elastic and cost(text) < budget:
            for i, _, turns in units:
                item = items[i][0]
                if not isinstance(item, Turn):
                    continue
                for t in sorted(turns, key=lambda t: t.turn_id != item.turn_id):
                    key = t.turn_id
                    lo, hi = len(excerpts[key]), len(t.content)
                    if lo >= hi:
                        continue
                    before = lo
                    # Try the complete source first. Refine only the last partial span.
                    for attempt in range(11):
                        if hi <= lo:
                            break
                        cap = hi if not attempt else (lo + hi + 1) // 2
                        prior = excerpts[key]
                        excerpts[key] = window(t.content, query, cap)
                        candidate = assemble(selected, excerpts)
                        if cost(candidate) <= budget:
                            lo, text = cap, candidate
                        else:
                            hi = cap - 1
                            excerpts[key] = prior
                    expanded += int(lo > before)
        return text, expanded

    expanded = 0
    if protect_primary:
        _, expanded = expand(selected)

    for group in groups[len(first):]:
        if len(selected) < len(first):
            break
        i, _, turns = group
        if isinstance(items[i][0], Turn):
            for t in turns:
                excerpts[t.turn_id] = window(t.content, query, 600 if t.role == "assistant" else 760)
        if cost(assemble([*selected, group], excerpts)) > budget:
            break
        selected.append(group)

    included = {t.turn_id for _, _, turns in selected for t in turns}
    optional = 0
    for pos, (i, key, turns) in enumerate(selected):
        for t in reverse.get(i, ()):
            if t.turn_id in included:
                continue
            excerpts[t.turn_id] = window(t.content, query, 600)
            trial = selected.copy()
            trial[pos] = (i, key, [*turns, t])
            if cost(assemble(trial, excerpts)) <= budget:
                selected = trial
                included.add(t.turn_id)
                optional += 1
            break

    # Extra same-session context can only spend the remaining budget after all main anchors.
    added = 0
    if context and len(selected) >= len(first):
        for pos, (i, key, turns) in enumerate(selected):
            anchor = items[i][0]
            if not isinstance(anchor, Turn):
                continue
            for t in context.get(anchor.turn_id, ()):
                if t.turn_id in included or t.session_id != anchor.session_id:
                    continue
                excerpts[t.turn_id] = window(t.content, query, 600)
                trial = selected.copy()
                group = sorted([*turns, t], key=lambda row: row.turn_seq)
                trial[pos] = (i, chronological_key(group[0].created_at, group[0].turn_seq), group)
                if cost(assemble(trial, excerpts)) <= budget:
                    selected, turns = trial, group
                    included.add(t.turn_id)
                    added += 1
    if diagnostics is not None and context:
        diagnostics["session_neighbors"] = added
    text, extra = expand(selected[len(first):] if protect_primary else selected)
    expanded += extra
    if packed_ids is not None:
        packed_ids.update(included)
    if diagnostics is not None:
        diagnostics.update(available=budget - (count("\n\n".join(sections) + "\n\n") if sections else 0),
                           priority=len(first), scale=scale, retained=min(len(first), len(selected)),
                           fillers=max(0, len(selected) - len(first)), reverse=optional, expanded=expanded)
    return text, [g[0] for g in selected]
