"""Normalise the public LongMemEval-S and LoCoMo QA releases without rewriting their turns."""

import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path


LONGMEMEVAL_URL = "https://github.com/xiaowu0162/LongMemEval#-dataset-format"
LONGMEMEVAL_DATA_URL = "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned"
LOCOMO_URL = "https://github.com/snap-research/locomo#data"
LOCOMO_DATA_URL = "https://github.com/snap-research/locomo/blob/main/data/locomo10.json"

LONGMEMEVAL_TYPES = {
    "single-session-user", "single-session-assistant", "single-session-preference",
    "knowledge-update", "multi-session", "temporal-reasoning",
}
LOCOMO_TYPES = {
    1: "multi-session", 2: "temporal-reasoning", 3: "open-domain",
    4: "single-session", 5: "abstention",
}


@dataclass(frozen=True)
class Message:
    ref: str
    speaker: str
    text: str


@dataclass(frozen=True)
class Session:
    ref: str
    date: str
    messages: tuple[Message, ...]
    evidence_ref: str | None = None


@dataclass(frozen=True)
class Question:
    benchmark: str
    ref: str
    corpus: str
    task: str
    official_task: str | int
    text: str
    answer: object
    date: str
    sessions: tuple[Session, ...]
    evidence: tuple[str, ...]
    evidence_unit: str


def array_rows(stream) -> Iterator[dict]:
    decoder = json.JSONDecoder()
    chunk_size = 65536
    buffer = ""
    position = 0

    def fill() -> bool:
        nonlocal buffer, position
        chunk = stream.read(chunk_size)
        buffer = buffer[position:] + chunk
        position = 0
        return bool(chunk)

    def peek() -> str:
        nonlocal position
        while True:
            while position < len(buffer) and buffer[position].isspace():
                position += 1
            if position < len(buffer):
                return buffer[position]
            if not fill():
                return ""

    if peek() != "[":
        raise ValueError("Expected a JSON array")
    position += 1
    if peek() != "]":
        while True:
            if peek() != "{":
                raise ValueError("Expected a JSON object in the dataset array")
            while True:
                try:
                    row, position = decoder.raw_decode(buffer, position)
                    break
                except json.JSONDecodeError:
                    if not fill():
                        raise
            yield row
            delimiter = peek()
            if delimiter == "]":
                break
            if delimiter != ",":
                raise ValueError("Expected ',' or ']' after a JSON object")
            position += 1
    position += 1
    if peek():
        raise ValueError("Unexpected data after the JSON array")


def dataset_rows(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8-sig") as stream:
        first = stream.read(1)
        while first and first.isspace():
            first = stream.read(1)
        stream.seek(0)
        if first == "[":
            yield from array_rows(stream)
            return
        first_line = next((line for line in stream if line.strip()), "")
        if not first_line:
            return
        try:
            first_row = json.loads(first_line)
        except json.JSONDecodeError:
            first_row = json.loads(first_line + stream.read())
        if not isinstance(first_row, dict):
            raise ValueError("A dataset record must be a JSON object")
        yield first_row
        for number, line in enumerate(stream, 2):
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"Dataset row {number} must be a JSON object")
                yield row


def nonempty(value, field) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def list_field(value, field) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be an array")
    return value


def longmemeval_question(row: dict) -> Question:
    ref = nonempty(row["question_id"], "question_id")
    official_task = nonempty(row["question_type"], "question_type")
    if official_task not in LONGMEMEVAL_TYPES:
        raise ValueError(f"Unknown LongMemEval question type {official_task!r}")
    session_refs = list_field(row["haystack_session_ids"], "haystack_session_ids")
    if not all(isinstance(ref, str) and ref.strip() for ref in session_refs):
        raise ValueError("haystack_session_ids must contain nonempty strings")
    dates = list_field(row["haystack_dates"], "haystack_dates")
    haystack = list_field(row["haystack_sessions"], "haystack_sessions")
    if not len(session_refs) == len(dates) == len(haystack):
        raise ValueError("LongMemEval haystack arrays must align")
    session_gold = tuple(dict.fromkeys(list_field(row["answer_session_ids"], "answer_session_ids")))
    turn_gold, sessions = [], []
    occurrences = Counter()
    original_refs = set(session_refs)
    for session_ref, date, turns in zip(session_refs, dates, haystack, strict=True):
        occurrences[session_ref] += 1
        replay_ref = session_ref
        if occurrences[session_ref] > 1:
            replay_ref = f"{session_ref}#{occurrences[session_ref]}"
            while replay_ref in original_refs:
                replay_ref += "#"
        messages = []
        for index, turn in enumerate(list_field(turns, "haystack session"), 1):
            speaker = turn["role"]
            if speaker not in {"user", "assistant"}:
                raise ValueError(f"Invalid LongMemEval turn role {speaker!r}")
            message_ref = f"{replay_ref}:{index}"
            content = turn["content"]
            if not isinstance(content, str):
                raise ValueError("LongMemEval turn content must be text")
            messages.append(Message(message_ref, speaker, content))
            if turn.get("has_answer") is True:
                turn_gold.append(message_ref)
        sessions.append(Session(replay_ref, nonempty(date, "haystack date"), tuple(messages), session_ref))
    abstention = ref.endswith("_abs")
    return Question(
        "longmemeval", ref, ref, "abstention" if abstention else official_task, official_task,
        nonempty(row["question"], "question"), row["answer"], nonempty(row["question_date"], "question_date"),
        tuple(sessions), () if abstention else tuple(turn_gold) or session_gold, "turn" if turn_gold else "session",
    )


def locomo_questions(row: dict) -> Iterator[Question]:
    corpus = nonempty(row["sample_id"], "sample_id")
    conversation = row["conversation"]
    by_session = sorted(
        (int(match.group(1)), key) for key in conversation if (match := re.fullmatch(r"session_(\d+)", key))
    )
    if not by_session:
        raise ValueError("LoCoMo conversation has no numbered sessions")
    sessions = []
    dialog_refs = set()
    for _, key in by_session:
        messages = []
        for turn in list_field(conversation[key], key):
            ref = nonempty(turn["dia_id"], "dia_id")
            if ref in dialog_refs:
                raise ValueError(f"Duplicate LoCoMo dialog ID {ref!r}")
            dialog_refs.add(ref)
            content = turn["text"]
            if not isinstance(content, str):
                raise ValueError("LoCoMo dialog text must be a string")
            if turn.get("blip_caption"):
                content += f"\n[Shared image caption: {turn['blip_caption']}]"
            messages.append(Message(ref, nonempty(turn["speaker"], "speaker"), content))
        date = nonempty(conversation[f"{key}_date_time"], f"{key}_date_time")
        sessions.append(Session(key, date, tuple(messages)))
    frozen = tuple(sessions)
    for index, qa in enumerate(list_field(row["qa"], "qa")):
        category = qa["category"]
        if type(category) is not int or category not in LOCOMO_TYPES:
            raise ValueError(f"Invalid LoCoMo category {category!r}")
        turn_gold = []
        for item in list_field(qa.get("evidence") or [], "evidence"):
            if not isinstance(item, str):
                raise ValueError("LoCoMo evidence IDs must be strings")
            turn_gold.extend(ref.strip(" ()") for ref in item.split(",") if ref.strip(" ()"))
        answer = qa.get("adversarial_answer", qa.get("answer")) if category == 5 else qa["answer"]
        yield Question(
            "locomo", f"{corpus}:{index}", corpus, LOCOMO_TYPES[category], category,
            nonempty(qa["question"], "question"), answer, "", frozen,
            () if category == 5 else tuple(dict.fromkeys(turn_gold)), "turn",
        )


def load_questions(path: Path, benchmark: str) -> Iterator[Question]:
    by_benchmark = {"longmemeval": lambda row: (longmemeval_question(row),), "locomo": locomo_questions}
    parse = by_benchmark[benchmark]
    seen = set()
    for index, row in enumerate(dataset_rows(path), 1):
        try:
            for question in parse(row):
                if question.ref in seen:
                    raise ValueError(f"Duplicate question ID {question.ref!r}")
                seen.add(question.ref)
                yield question
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"{path.name}, dataset object {index}: {exc}") from exc
