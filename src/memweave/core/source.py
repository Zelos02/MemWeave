"""Provenance metadata shared by archive assembly and rerank display."""

import re

from memweave.schemas import Memory, Turn

_RECORDED_HEADER = re.compile(
    r"\A\[Recorded session date:[ \t]*(?P<date>[^\r\n]+?);[ \t]*"
    r"original speaker:[ \t]*(?P<speaker>[^\]\r\n]+)\]",
)


def source_metadata(turn: Turn) -> dict[str, str]:
    header = _RECORDED_HEADER.match(turn.content)
    if header and header["date"].strip() and header["speaker"].strip():
        return {"source_recorded_date": header["date"].strip(), "source_speaker": header["speaker"].strip()}
    return {"source_created_at": turn.created_at.isoformat()}


def is_assistant_turn(turn: Turn) -> bool:
    header = _RECORDED_HEADER.match(turn.content)
    return turn.role == "assistant" or bool(header and header["speaker"].strip().casefold() == "assistant")


def memory_rerank_text(memory: Memory, source: Turn | None) -> str:
    if source is None:
        return memory.content
    metadata = source_metadata(source)
    if "source_recorded_date" in metadata:
        prefix = (f"[Recorded session date: {metadata['source_recorded_date']}; "
                  f"original speaker: {metadata['source_speaker']}]")
    else:
        prefix = f"[Source created at: {metadata['source_created_at']}]"
    return f"{prefix}\n{memory.content}"
