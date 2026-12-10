"""Load built-in and local JSON profiles for prompting and slot normalization."""

import json
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from memweave.schemas import CoreBlock, Identifier, MemoryType

ProfileId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
SLOT_GUIDANCE = "涉及已有槽位时，必须沿用完全一致的 slot_key。推荐槽位仅用于新增字段。"


class SlotConflictRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["numeric_exceeds", "incompatible_values"]
    slot_a: Identifier
    slot_b: Identifier
    values_a: list[str] = Field(default_factory=list, max_length=20)
    values_b: list[str] = Field(default_factory=list, max_length=20)
    title: str = Field(min_length=1, max_length=120)
    detail: str = Field(default="", max_length=400)
    question: str = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def validate_rule(self):
        if self.slot_a == self.slot_b:
            raise ValueError("Conflict rule slots must be distinct")
        if self.kind == "incompatible_values" and (not self.values_a or not self.values_b):
            raise ValueError("incompatible_values rule requires values_a and values_b")
        return self


class StudioProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    examples: list[str] = Field(default_factory=list, max_length=8)
    followup: str = "我们之前确认了哪些信息？请注明来源。"
    state_placeholder: str = "例如 current_goal"


def alias_key(slot: str) -> str:
    return "_".join(slot.strip().casefold().replace("-", " ").split())


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: ProfileId
    label: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    instructions: str = Field(default="", max_length=2000)
    recommended_slots: dict[Identifier, str] = Field(default_factory=dict, max_length=40)
    slot_aliases: dict[Identifier, list[Identifier]] = Field(default_factory=dict, max_length=40)
    numeric_slots: list[Identifier] = Field(default_factory=list, max_length=40)
    slot_types: dict[Identifier, MemoryType] = Field(default_factory=dict, max_length=40)
    proactive_clarification: bool = False
    required_slots: dict[Identifier, str] = Field(default_factory=dict, max_length=20)
    slot_conflicts: list[SlotConflictRule] = Field(default_factory=list, max_length=20)
    studio: StudioProfile = Field(default_factory=StudioProfile)

    @model_validator(mode="after")
    def unique_aliases(self):
        owners: dict[str, str] = {}
        canonical = self.recommended_slots.keys() | self.slot_types.keys() | self.slot_aliases.keys() | set(self.numeric_slots)
        for slot in sorted(canonical):
            for alias in (slot, *self.slot_aliases.get(slot, ())):
                key = alias_key(alias)
                if owners.setdefault(key, slot) != slot:
                    raise ValueError(f"Ambiguous slot alias: {alias}")
        return self

    def canonical_slot(self, slot: str) -> str:
        key = alias_key(slot)
        for canonical, aliases in self.slot_aliases.items():
            if key == alias_key(canonical) or any(key == alias_key(alias) for alias in aliases):
                return canonical
        return slot

    def prompt_view(self) -> dict:
        return {
            key: value for key in ("instructions", "recommended_slots", "slot_aliases", "numeric_slots", "slot_types")
            if (value := getattr(self, key))
        }

    def public_view(self) -> dict:
        return self.model_dump(include={
            "id", "label", "description", "recommended_slots", "proactive_clarification", "required_slots", "studio",
        })


def existing_slot_keys(blocks: list[CoreBlock]) -> dict[str, list[str]]:
    return {
        "task_state": sorted({key for block in blocks if block.block_type == "task_state" for key in block.content_json}),
        "preference": sorted({key for block in blocks if block.block_type == "user_profile" for key in block.content_json}),
    }


_BUILTINS = {
    name: Profile.model_validate_json(files(__package__).joinpath(f"{name}.json").read_text(encoding="utf-8"))
    for name in ("general", "academic", "coding", "campus_service", "project_collab")
}
GENERAL = _BUILTINS["general"]


class ProfileCatalog:
    def __init__(self, default: str = "general", path: Path | None = None):
        self.profiles = _BUILTINS.copy()
        if path is None and default.lower().endswith(".json"):
            path, default = Path(default), ""
        if path is not None:
            path = Path(path)
            profile_files = sorted(path.glob("*.json")) if path.is_dir() else [path]
            loaded = {}
            for item in profile_files:
                profile = Profile.model_validate(json.loads(item.read_text(encoding="utf-8-sig")))
                if profile.id in loaded:
                    raise ValueError(f"Duplicate Profile ID: {profile.id}")
                loaded[profile.id] = profile
            self.profiles.update(loaded)
            if not default:
                default = next(iter(loaded))
        if default not in self.profiles:
            raise ValueError(f"Unknown default Profile: {default}")
        self.default = self.profiles[default]

    def resolve(self, profile_id: str | None) -> Profile:
        return self.default if profile_id is None else self.profiles[profile_id]

    def public_view(self) -> dict:
        return {"default_profile_id": self.default.id, "profiles": [profile.public_view() for profile in self.profiles.values()]}
