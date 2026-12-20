"""Settings boundary for project stdio, generated registrations and the setup check."""
from dataclasses import fields
from collections.abc import Mapping
import os

from .config import Settings, _LOCAL_PRESETS, _OFFLINE_PRESETS
from .project_runtime import MODES

PRESETS = tuple(_LOCAL_PRESETS)
OFFLINE = frozenset({"", *_OFFLINE_PRESETS})


def providers(mode, preset):
    if mode not in MODES or (preset and (mode != "local" or preset not in PRESETS)):
        raise ValueError("Only local mode accepts a preset")
    if mode == "openai":
        return ("CHAT", "EMBEDDING", "CONSOLIDATION")
    return () if preset in OFFLINE else ("CHAT",)


def environment(mode, preset, source=None):
    """Look up individual keys. Even iterating over environ.items() would read unrelated secrets."""
    groups = providers(mode, preset)
    source = os.environ if source is None else source
    values = {"MEMWEAVE_MODE": mode, "MEMWEAVE_LOCAL_PRESET": preset}
    keys = [f"{group}_{part}" for group in groups for part in ("BASE_URL", "API_KEY", "MODEL", "THINKING")]
    if mode == "local" and preset not in ("", "local-fast"):
        keys.extend(("MEMWEAVE_LOCAL_EMBED_CACHE_DIR", "MEMWEAVE_LOCAL_EMBED_THREADS"))
    # A restricted provider accessor only grants the required keys. Forward an
    # optional override from a project environment without enumerating it.
    if preset == "local-hybrid" and isinstance(source, Mapping) and "MEMWEAVE_LOCAL_HYBRID_TAIL_BACKFILL" in source:
        keys.append("MEMWEAVE_LOCAL_HYBRID_TAIL_BACKFILL")
    for key in keys:
        if value := source.get(key):
            values[key] = value
    return values


def settings(values):
    config = Settings.from_mapping(values)
    if config.local_embed:
        from .cli_model import MODELS, cache_root, safe_path

        folder = cache_root(config.local_embed_cache_dir) / config.local_embed_model
        model = MODELS["bge" if config.local_preset == "query-pro-bge" else "e5"]
        for name in model.hashes:
            safe_path(folder / name)
    for group in providers(config.mode, config.local_preset):
        getattr(config, group.lower()).require(group)
    return config


def egress(mode, preset):
    from .doctor import _egress

    groups = providers(mode, preset)
    result = _egress(Settings.from_mapping(environment(mode, preset, {})))
    result["required_env"] = [f"{g}_{key}" for g in groups for key in ("BASE_URL", "MODEL", "API_KEY")]
    return result


def offline_profile(config):
    """Attest only an unmodified offline preset, never provider settings or cache paths."""
    if config.mode != "local" or config.local_preset not in OFFLINE:
        return None
    expected = Settings.from_mapping(environment("local", config.local_preset, {}))
    # These differ between the authenticated daemon and stdio by construction.
    independent = {"sqlite_path", "qdrant_path", "qdrant_collection", "api_key", "allowed_tenants",
                   "api_tokens", "api_tokens_file", "metrics_public", "token_registry",
                   "default_tenant_id", "default_user_id", "default_project_id", "default_task_id",
                   "default_session_id", "default_agent_id", "local_embed_cache_dir", "local_embed_threads"}
    if any(getattr(config, f.name) != getattr(expected, f.name)
           for f in fields(config) if f.name not in independent):
        return None
    return config.local_preset or "bm25"


def compatible(service, config):
    from .project_runtime import control

    profile = offline_profile(config)
    if not profile or service.mode != config.mode or service.hybrid != config.local_embed:
        return False
    if config.local_embed:
        expected = {"preset=local-hybrid", "calibrated", "mcp_paired_render", "local_fusion_v2",
                    "evidence_dates", "query_head_tail", "evidence_window", "mcp_pair_protect",
                    "session_diversity", "chrono_order", "evidence-v3", "packing-v08", "local_hybrid_tail_backfill"}
        parts = service.retrieval.split("+")
        if len(parts) != len(expected) or set(parts) != expected:
            return False
    elif service.retrieval != ("preset=local-fast" if config.local_preset else ""):
        return False
    return control(service, expected_profile=profile)
