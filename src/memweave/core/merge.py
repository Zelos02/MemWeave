"""Lossless combination of compatibility-approved memory changes."""

from pydantic import JsonValue


MERGE_MEMORY_TYPES = frozenset({"fact", "preference"})


class ConflictingValues(ValueError):
    """The two values describe incompatible scalar states in one field."""


class MergeTooLarge(ValueError):
    """Retaining both source statements would exceed the memory content limit."""


def combine_memory(old_content: str, old: JsonValue, new_content: str, new: JsonValue) -> tuple[str, JsonValue]:
    if old_content in new_content:
        content = new_content
    elif new_content in old_content:
        content = old_content
    else:
        content = f"{old_content}\n{new_content}"
    if len(content) > 50000:
        raise MergeTooLarge("The combined memory exceeds the content limit")
    return content, _combine(old, new, allow_lists=True)


def _combine(old: JsonValue, new: JsonValue, *, allow_lists: bool) -> JsonValue:
    if type(old) is type(new) and old == new:
        return old
    if old is None or new is None:
        return new if old is None else old
    if isinstance(old, dict) and isinstance(new, dict):
        merged = old.copy()
        for key, value in new.items():
            merged[key] = _combine(merged[key], value, allow_lists=False) if key in merged else value
        return merged
    if isinstance(old, list) or isinstance(new, list) or (allow_lists and isinstance(old, str) and isinstance(new, str)):
        values = list(old) if isinstance(old, list) else [old]
        for value in new if isinstance(new, list) else [new]:
            if not any(type(value) is type(item) and value == item for item in values):
                values.append(value)
        return values
    raise ConflictingValues("The new scalar value replaces a conflicting value")
