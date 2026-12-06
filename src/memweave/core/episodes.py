"""Deterministic same-session windows over authoritative conversation turns."""

import json
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from memweave.schemas import Episode, Scope, Turn

EPISODE_WINDOW_SIZE = 4
EPISODE_WINDOW_STRIDE = 2


@dataclass(frozen=True, slots=True)
class EpisodeMatch:
    episode_id: str
    session_id: str
    turns: tuple[Turn, ...]


def build_episodes(scope: Scope, turns: Iterable[Turn]) -> list[Episode]:
    identity = (scope.tenant_id, scope.user_id, scope.project_id, scope.task_id, scope.session_id)
    visible = sorted(
        (turn for turn in turns if turn.content.strip() and
         (turn.tenant_id, turn.user_id, turn.project_id, turn.task_id, turn.session_id) == identity),
        key=lambda turn: turn.turn_seq,
    )
    if not visible:
        return []
    final_start = max(0, len(visible) - EPISODE_WINDOW_SIZE)
    starts = list(range(0, final_start + 1, EPISODE_WINDOW_STRIDE))
    if starts[-1] != final_start:
        starts.append(final_start)
    episodes = []
    for start in starts:
        window = visible[start:start + EPISODE_WINDOW_SIZE]
        turn_ids = [turn.turn_id for turn in window]
        key = json.dumps(["memweave:episode", *identity, *turn_ids], ensure_ascii=False, separators=(",", ":"))
        episodes.append(Episode(
            **scope.model_dump(), episode_id=str(uuid5(NAMESPACE_URL, key)), turn_ids=turn_ids,
            start_turn_seq=window[0].turn_seq, end_turn_seq=window[-1].turn_seq, created_at=window[-1].created_at,
            content="\n\n".join(turn.content for turn in window), token_count=sum(turn.token_count for turn in window),
        ))
    return episodes
