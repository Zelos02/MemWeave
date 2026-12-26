"""Read-only configuration diagnostics. Never instantiate an inference or storage service."""

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path

from dotenv import dotenv_values

from . import __version__, local_embed, local_rerank
from .config import Settings, expand_local_preset

_FIELDS = (
    "local_embed", "local_embed_model", "local_calibrated", "local_fusion_v2",
    "elastic_l3", "session_neighbors", "query_planner", "local_listwise",
    "observer_v2", "observer_compact", "reflector_consolidate", "dual_granularity",
    "derived_backseed", "context_budget", "hook_token_budget",
)
_PACKAGES = ("sqlite3", "sqlite_vec", "onnxruntime", "tokenizers", "numpy", "psycopg")


def _local(path):
    # Refuse UNC paths and URI inputs before attempting filesystem discovery.
    raw = str(path)
    if raw.startswith(("\\\\", "//")) or re.match(r"^[a-zA-Z][\w+.-]+:", raw):
        raise ValueError("Use a local filesystem path")
    return path


def _cache_ready(root, model, *, rerank=False):
    if not re.fullmatch(r"[\w-][\w.-]*(?:/[\w-][\w.-]*)?", model):
        return False
    if rerank:
        expected = local_rerank.SHA256 if model == local_rerank.DEFAULT_MODEL else {}
    else:
        expected = {local_embed.DEFAULT_MODEL: local_embed.SHA256,
                    local_embed.BGE_MODEL: local_embed.BGE_SHA256}.get(model, {})
    try:
        root = _local(root.expanduser()).resolve()
        folder = (root / model).resolve()
        if not folder.is_relative_to(root):
            return False
        for name in expected or ("model.onnx", "tokenizer.json"):
            path = folder / name
            if not path.is_file() or not path.resolve().is_relative_to(folder) or not path.stat().st_size:
                return False
            if expected:
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected[name]:
                        return False
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _egress(cfg):
    modules = {}
    if cfg.mode == "openai":
        modules.update(chat="prompts and assembled context", embedding="documents and queries",
                       consolidation="turns, summaries and current records")
        if cfg.rerank.model:
            modules["rerank"] = "query and candidate documents"
    if cfg.query_planner:
        modules["planner"] = "question"
    if cfg.local_listwise:
        modules["listwise"] = "question and authorized candidate excerpts"
    if cfg.adaptive_hop:
        modules["adaptive_hop"] = "question and selected evidence"
    if cfg.observer_consolidate or cfg.observer_v2 or cfg.observer_compact:
        modules["observer"] = "authorized turn windows and related slots during consolidation"
    if cfg.reflector_consolidate:
        modules["reflector"] = "facts and observation summaries during consolidation"
    return {"offline_only": not modules, "modules": list(modules), "data": modules}


def _display_path(path, env):
    if env.get("MEMWEAVE_API_TOKENS") or env.get("MEMWEAVE_API_TOKENS_FILE"):
        return "[redacted]"
    text = str(path)
    if re.search(r"(?i)@|://|sk-|bearer|password|api[_-]?key|[\r\n]", text):
        return "[redacted]"
    if any(value and value in text for key, value in env.items()
           if key.endswith(("_KEY", "_TOKEN", "_PASSWORD", "_DSN", "_URL"))):
        return "[redacted]"
    if path.is_absolute():
        return str(Path("~") / path.relative_to(Path.home())) if path.is_relative_to(Path.home()) else text
    return text


def _storage(cfg, override, env, warnings):
    if cfg.postgres_dsn and override is None:
        return {"backend": "postgres", "dsn_configured": True}
    path = _local(override or cfg.sqlite_path)
    report = {"backend": "sqlite", "path": _display_path(path, env), "exists": path.is_file()}
    if not report["exists"]:
        warnings.append("SQLite file is absent. Nothing was initialized.")
        return report
    # immutable prevents SQLite from creating -shm or -wal files even for WAL databases.
    if Path(str(path) + "-wal").is_file():
        warnings.append("WAL present. Counts reflect the checkpointed main file only.")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            counts = {}
            for name in ("turns", "memories", "session_scenes"):
                counts[name] = db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] if name in tables else None
            counts["observer_cursors"] = db.execute(
                """SELECT count(*) FROM memory_audit_logs WHERE action='NOOP' AND created_by='sleep_worker'
                   AND (reason LIKE 'observer/v1 %' OR reason LIKE 'observer/v2 %')"""
            ).fetchone()[0] if "memory_audit_logs" in tables else None
            report.update(counts)
            if None in counts.values():
                warnings.append("Some MemWeave tables are missing. No migration was attempted.")
    except sqlite3.Error:
        warnings.append("Cannot read SQLite statistics. Check the database format and permissions.")
    return report


def _probe_postgres(cfg, warnings):
    result = dict(reachable=False, pgvector_version=None, schema_version=None, turns=None,
                  memories=None, session_scenes=None, error=None)

    def fail(code):
        result["error"] = code
        warnings.append(f"PostgreSQL read-only probe: {code}")
        return result

    try:
        import psycopg
        from psycopg import sql
    except ImportError:
        return fail("driver_missing")
    except Exception:
        return fail("probe_failed")
    try:
        db = psycopg.connect(cfg.postgres_dsn, connect_timeout=3)
    except Exception:
        return fail("unreachable")
    result["reachable"] = True
    try:
        with db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '3s'")
            schema = cfg.postgres_schema
            if (not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema)
                    or schema.startswith("pg_") or schema == "information_schema"):
                return fail("schema_missing")
            db.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
            extension = db.execute("SELECT extversion FROM pg_catalog.pg_extension WHERE extname = 'vector'").fetchone()
            if extension:
                result["pgvector_version"] = extension[0]
            missing = False
            for table in ("schema_migrations", "turns", "memories", "session_scenes"):
                relation = sql.Identifier(schema, table)
                if db.execute("SELECT pg_catalog.to_regclass(%s)", (relation.as_string(db),)).fetchone()[0] is None:
                    missing = True
                    continue
                if table == "schema_migrations":
                    result["schema_version"] = db.execute(
                        sql.SQL("SELECT max(version) FROM {}").format(relation)
                    ).fetchone()[0]
                else:
                    result[table] = db.execute(sql.SQL("SELECT count(*) FROM {}").format(relation)).fetchone()[0]
            if missing:
                return fail("schema_missing")
        return result
    except Exception:
        return fail("probe_failed")


class _DiagnosticError(ValueError):
    """Only constant messages and trusted field names can be surfaced to CLI users."""


def inspect_settings(env_file=None, db_path=None, *, probe_db=False):
    path = _local(env_file or Path(".env"))
    if env_file is not None and not path.is_file():
        raise _DiagnosticError("The selected configuration file is missing.")
    values = dotenv_values(path) if path.is_file() else {}
    env = {**values, **os.environ}
    # Do not resolve a configured network share during Settings validation.
    for key in ("MEMWEAVE_SQLITE_PATH", "MEMWEAVE_QDRANT_PATH", "QDRANT_PATH"):
        if env.get(key):
            _local(Path(env[key]))
    try:
        expanded = expand_local_preset(env)
    except ValueError:
        raise _DiagnosticError("MEMWEAVE_LOCAL_PRESET requires local mode and a known preset name.") from None
    cfg = Settings.from_mapping(env)
    if cfg.mode == "openai":
        # Match the providers required by create_app when no test doubles are injected.
        for group in ("chat", "embedding", "consolidation"):
            try:
                getattr(cfg, group).require(group.upper())
            except ValueError:
                raise _DiagnosticError(f"Missing {group} provider settings for openai mode.") from None

    def source(name):
        key = "MEMWEAVE_" + name.upper()
        if key in env:
            if not env[key]:
                return "default"
            return "env" if key in os.environ else "env_file"
        return "preset:" + cfg.local_preset if key in expanded else "default"

    settings = {}
    extra = ["local_hybrid_tail_backfill"] if cfg.local_preset == "local-hybrid" else []
    for name in (*_FIELDS, *extra):
        value = getattr(cfg, name)
        if name == "local_embed_model" and value not in (local_embed.DEFAULT_MODEL, local_embed.BGE_MODEL):
            value = "[custom model]"
        settings[name] = {"value": value, "source": source(name)}
    if cfg.local_embed and expanded.get("MEMWEAVE_VECTOR_BACKEND") == "sqlite_vec":
        settings["local_embed"]["source"] = source("vector_backend")
    if cfg.local_calibrated and not cfg.local_preset and (cfg.local_rerank or cfg.local_fusion_v2):
        settings["local_calibrated"]["source"] = source("local_rerank" if cfg.local_rerank else "local_fusion_v2")

    warnings = []
    if cfg.mode == "fake":
        warnings.append("Demo mode (fake). Set MEMWEAVE_MODE=local for offline SQLite search.")
    deps = {key: find_spec(key) is not None for key in _PACKAGES}
    deps["model_cache_ready"] = None
    if cfg.local_embed:
        if not all(deps[k] for k in ("sqlite_vec", "onnxruntime", "tokenizers", "numpy")):
            warnings.append("Missing optional dependencies. Install memweave-ai[local-embed].")
        deps["model_cache_ready"] = _cache_ready(cfg.local_embed_cache_dir, cfg.local_embed_model)
        if not deps["model_cache_ready"]:
            warnings.append("Embedding cache missing or invalid. Prepare local model files first.")
    if cfg.local_rerank:
        deps["reranker_cache_ready"] = _cache_ready(cfg.local_rerank_cache_dir, cfg.local_rerank_model, rerank=True)
        if not deps["reranker_cache_ready"]:
            warnings.append("Reranker cache missing or invalid.")
    if cfg.postgres_dsn and not deps["psycopg"]:
        warnings.append("PostgreSQL requires memweave-ai[postgres].")
    storage = _storage(cfg, db_path, env, warnings)
    if probe_db and cfg.postgres_dsn and db_path is None:
        storage["probe"] = _probe_postgres(cfg, warnings)
    egress = _egress(cfg)
    if not egress["offline_only"] and not all((cfg.chat.model, cfg.chat.base_url, cfg.chat.api_key)):
        warnings.append("Chat provider settings incomplete. Model-assisted features may be unavailable.")
    if "observer" in egress["modules"] and storage["backend"] == "sqlite" and not storage.get("session_scenes"):
        warnings.append("No verified scenes found. Run authorized consolidation explicitly before relying on them.")
    return {
        "version": __version__, "license": "Apache-2.0", "mode": cfg.mode, "mode_source": source("mode"),
        "local_preset": cfg.local_preset, "preset_source": source("local_preset"), "settings_sources": settings,
        "budgets": {"context_budget": cfg.context_budget, "hook_token_budget": cfg.hook_token_budget,
                    "elastic_l3_reachable": cfg.elastic_l3 and cfg.context_budget >= 3200},
        "data_egress": egress, "dependencies": deps, "storage": storage, "warnings": warnings,
    }


def diagnose(env_file=None, db_path=None, *, as_json=False, probe_db=False):
    try:
        report = inspect_settings(env_file, db_path, probe_db=probe_db)
    except (ValueError, OSError, RuntimeError, TypeError) as exc:
        # Never print parser exceptions. They can contain raw environment values or paths.
        reason = (str(exc) if isinstance(exc, _DiagnosticError) else
                  "Check mode, conflicting flags, budgets and local file paths.")
        error = "Invalid configuration. " + reason
        print(json.dumps({"error": error}) if as_json else error)
        return 2
    if as_json:
        print(json.dumps(report, sort_keys=True))
    else:
        print(f"MemWeave {report['version']}   {report['license']}")
        print(f"Mode  {report['mode']} ({report['mode_source']})")
        print(f"Preset  {report['local_preset'] or '(empty)'} ({report['preset_source']})")
        for name, setting in report["settings_sources"].items():
            print(f"  {name:<24} {str(setting['value']):<32} {setting['source']}")
        for section in ("budgets", "storage", "dependencies", "data_egress"):
            print(section.replace("_", " ").title())
            for key, value in report[section].items():
                if key == "data":
                    for module, detail in value.items():
                        print(f"  {module:<24} {detail}")
                else:
                    print(f"  {key:<24} {json.dumps(value, ensure_ascii=True)}")
        for warning in report["warnings"]:
            print("Warning  " + warning)
    return 0
