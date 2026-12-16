<div align="center">

# MemWeave

**Local-First, Verifiable Bi-Temporal Memory Engine**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.9.0-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-1%2C152%20passes-16A34A.svg)](tests/)
[![LongMemEval-S Blind](https://img.shields.io/badge/LongMemEval--S%20Blind-88.0%25%20%7C%200%20write%20LLM-059669.svg)](docs/BENCHMARKS_V09.md)
[![LoCoMo Blind](https://img.shields.io/badge/LoCoMo%20conv--50%20Blind-74%25%20%7C%20--79%25%20tok-7C3AED.svg)](docs/BENCHMARKS_V09.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

*Zero Neo4j · Zero Mandatory Vector Server · SQLite (`sqlite-vec`) / PostgreSQL 16 Parity · Verbatim `[turn:<uuid>]` Auditing · Leak-Free `as_of` Queries*

[Why MemWeave](#why-memweave) · [Architecture & Presets](#architecture--7-local-presets) · [v0.9.0 Blind Benchmarks](#v090-blind-benchmarks--performance) · [Quickstart](#quickstart) · [MCP v2 & Ecosystem](#mcp-v2--agent-ecosystem) · [Production Setup](#production-configuration)

</div>

---

## Why MemWeave?

Long-horizon chat and coding agents fail in three predictable ways: **full-context prompts inflate latency and token bills**, **naive RAG resurfaces superseded facts that pollute current state**, and **distilled summaries lose verbatim provenance when you need to audit what was actually said**.

MemWeave builds an auditable, bi-temporal memory layer on a **single authoritative SQLite (`FTS5` + optional `sqlite-vec`) or PostgreSQL 16 (`GIN` + `pgvector`) store**—running 100% offline out of the box, with opt-in tiers for on-device ONNX vectors, multi-view query planning, listwise evidence selection, and dual-granularity cognitive consolidation:

- **Verbatim `[turn:<uuid>]` Provenance**: Every recalled fact, scene observation, and conflict warning is bound to authorized `source_turn_id`s that agents or users can inspect verbatim via `memweave_get_source_turn`.
- **Bi-Temporal Integrity & Zero Future Leaks**: `current` queries automatically suppress superseded or retracted sources; `as_of` point-in-time queries enforce strict temporal visibility across turns, fact versions, and observation capsules (**0 future leaks across 9,100+ historical checks**).
- **True Local-First, Single-Transaction Storage**: Optional `sqlite-vec` + CPU INT8 ONNX (`e5-small` / `BAAI/bge-m3`) keeps raw turns, FTS, and vectors in the same SQLite database with atomic rollback—zero Neo4j, zero external vector server, and up to **27.3× faster** than Qdrant Local at 10k turns.
- **Elastic Packing for Both Long & Short Conversations**: Token-budget-driven elastic L3 packing, role-agnostic same-session `±1` neighbor context, and derived-to-raw back-seeding (`Layer A/B → Layer C`) handle both 100k-token archives and short-turn dialogues without wasting budget.
- **Drop-In Agent Ecosystem**: **11 MCP v2 tools** (Streamable HTTP & stdio), zero-extra-dep sync/async Python SDK, Windows one-click Codex launcher, MemWeave Studio console, and ready-to-use adapters for **Codex, Claude Code, Cursor, Antigravity, WPS Comate, LangGraph, and OpenAI Agents SDK**.

---

## Architecture & 7 Local Presets

### Layered Memory & Retrieval Pipeline

![MemWeave v0.9.0 Architecture](docs/assets/architecture.png)

### 7 Opt-In Local Presets (`MEMWEAVE_LOCAL_PRESET`)

To preserve 100% backward compatibility, **`MEMWEAVE_LOCAL_PRESET` defaults to empty** (plain offline SQLite FTS5 BM25). Under `MEMWEAVE_MODE=local`, pick any preset below—any individual environment flag still overrides its preset (see [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md) for install, offline model cache, and rollback instructions):

| Preset | Best For | Write LLM | Query LLM | Vector Model | Highlights |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `local-fast` | Pure offline speed | None | None | None | SQLite FTS5 BM25, zero model weights, zero network |
| `local-hybrid` | Pure offline semantic hybrid | None | None | `e5-small` | Calibrated BM25 + E5, dates, windows, chrono order; 0 cloud calls |
| `query-pro` | **Zero-write-cost workhorse** | **None** | Yes | `e5-small` | 4,800 budget + Planner + Listwise + Elastic L3 + `±1` neighbors (**88.0%** LongMemEval blind) |
| **`query-pro-bge`** | **Zero-write strong-vector lead** | **None** | Yes | **`BAAI/bge-m3`** | Same as `query-pro` with BGE-M3 (**74/100** LoCoMo `conv-50` blind, **-79%** input tokens) |
| `cognitive-offline` | Zero-query-LLM cognitive memory | Yes | **None** | `e5-small` | Observer V2 + Reflector + Back-Seeding; 0 cloud calls at query time (**82.0%** LongMemEval blind) |
| **`cognitive-full`** | **Lightweight E5 full cognitive** | Yes | Yes | `e5-small` | 135 MB E5 + dual-granularity + Back-Seeding (**86.0%** LongMemEval; ties full-context on LoCoMo multi-hop) |
| `cognitive-compact` | Experimental low-cost consolidation | Low (-57%) | Yes | `e5-small` | Compact windowing (experimental; did not pass LoCoMo non-inferiority gate) |

---

## `v0.9.0` Blind Benchmarks & Performance

All numbers below come from locked-code, anonymous blind-judged `v0.9.0` evaluations with zero retries/cherry-picking, full source-DB verification, and point-in-time leak audits. See [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md) and [CHANGELOG.md](CHANGELOG.md) for confidence intervals, funnel diagnostics, cost breakdowns, and explicit caveats.

![MemWeave v0.9.0 Blind Benchmarks](docs/assets/benchmarks.png)

### 1. LongMemEval-S 50-Q Zero-Overlap Unseen Blind (100k-Token Histories)

> Same model across all tracks (`deepseek-v4.1-flash-1214`, thinking enabled `max_tokens=8192` for reader; non-thinking elsewhere). 50 brand-new questions with zero background overlap.

| Track | Blind Accuracy | vs Default Base | Write LLM Cost | Key Audit Checks |
| :--- | :---: | :---: | :---: | :--- |
| `No-Memory` (lower bound) | 2.0% (1/50) | — | None | — |
| `Base-MCP` (default BM25) | 30.0% (15/50) | Baseline | None | — |
| `V09-Offline-MCP` (0 query LLM) | **82.0% (41/50)** | **+52.0 pp** | Paid | 0 query-time LLM calls |
| `V09-Full-MCP` (E5 dual-granularity) | **86.0% (43/50)** | **+56.0 pp** | Paid | 153/153 visible citations · 9,116 `as_of` checks, 0 future leaks |
| **`V09-QueryOnly-4800-MCP`** | **88.0% (44/50)** | **+58.0 pp** | **None** | 41/43 strong-label verbatim (`S2=0, S3=0`) · 9/9 knowledge-update |

### 2. LoCoMo `conv-50` First-Time-Indexed 100-Q Zero-Code-Change Blind (22.7k Short-Turn Chat)

> Strictly zero code changes on a never-indexed conversation (`conv-50`, 5 historical P0 items excluded, 100 natural-distribution questions evaluated, 99 remaining questions reserved untouched), anchored against same-model `Full-Context`.

| Track | Strict Score | Format Sensitivity¹ | Cat 1 Multi-Hop | Cat 5 Abstain | Input Token Savings | Write LLM Cost |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `T0 Full-Context` (22.7k full text) | 79/100 | 79/100 | 9/16 | 19/22 (86.4%) | 0.0% | None |
| `T1 R4-QueryPro` (pre-elastic baseline) | 68/100 | 69/100 | 5/16 | 20/22 (90.9%) | 94.9% | None |
| **`T4 U-Full-E5` (135 MB E5 cognitive)** | **72/100** | **75/100** | **9/16** | **20/22 (90.9%)** | **78.5%** | Paid |
| **`T5 U-QueryPro-BGE` (0-write strong vec)** | **74/100** | **75/100** | 8/16 | **20/22 (90.9%)** | **79.0%** | **None** |

> ¹ **Format Sensitivity**: Strict scoring penalizes semantically correct answers with visible UUIDs that omitted outer citation brackets; with brackets normalized, both `T4` and `T5` reach **75/100 (94.9% of full-context)**. On a separate 100-Q natural-distribution set across `conv-43/47/49`, `U-Full-E5` tied `Full-Context` at **78/100** and `U-QueryPro-BGE` scored **77/100**.
>
> **Scope & Limitations**: Cross-project leaderboards use differing models and judges and are not directly rankable; same-run `Full-Context` is the primary anchor. On MemoryAgentBench, 23 ReDial recommendation items expect external movie entity IDs absent from dialogue text, resulting in `0/23` across all tracks under general QA judging—see [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md).

### 3. On-Device Engine & Dual-Backend Performance

![MemWeave v0.9.0 On-Device Performance](docs/assets/performance.png)

| Engineering Metric | Measured Result | Reference Comparison |
| :--- | :---: | :--- |
| **`sqlite-vec` 384-d E5 Top-20 Hot P95** | 1k **1.35 ms** · 10k **5.16 ms** · 50k **24.72 ms** | **11.4× / 27.3× / 27.1×** faster than Qdrant Local; **100%** exact Top-20 match |
| **50k Working Set RAM & Disk** | **131.9 MiB** RAM · **86.1 MiB** disk | Qdrant Local: 514.8 MiB RAM / 200.0 MiB disk |
| **10k-Turn Hybrid Hot Recall P95** | Auto hook **52.2 ms** · MCP **84.6 ms** | Includes scope checks, superseded-source guard & elastic packing |
| **Large-Archive `inactive_source_turn_ids` (3,600 active facts)** | P95 **43.8 ms** (SQLite / PG16 1,000-batch **0 diff**) | Down from 31.19 s (**712× speedup**) |
| **Automated Dual-Backend Test Suite** | **1,147+ passed** (0 failed) | SQLite + Docker PostgreSQL 16.16 parity |

---

## Quickstart

### 1. Local Mode & Opt-In Presets (Recommended)

Requires **Python 3.11+**. The base install supports offline SQLite FTS5 BM25; install `.[local-embed]` for in-database `sqlite-vec` + CPU ONNX embeddings:

```bash
# Base install (pure offline BM25, zero model dependencies)
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"

# Optional: sqlite-vec + CPU ONNX embeddings (E5 / BGE-M3)
.venv/bin/python -m pip install -e ".[local-embed]"
```

Minimal configuration (`.env` or environment variables; omit `MEMWEAVE_LOCAL_PRESET` to keep plain BM25):

```dotenv
MEMWEAVE_MODE=local
# Options: local-fast | local-hybrid | query-pro | query-pro-bge | cognitive-offline | cognitive-full | cognitive-compact
MEMWEAVE_LOCAL_PRESET=query-pro

# Required only for query-pro* / cognitive-* presets; local-fast & local-hybrid run 100% offline with no API key
CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-chat
```

See [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md) for offline model cache paths, per-flag overrides, and rollback steps.

### 2. Windows One-Click Setup for Codex

No GPU, Docker, or vector server required. Double-click [`Start MemWeave.cmd`](<Start MemWeave.cmd>) to register the loopback service and project hooks:

1. On first run without `.env`, choose **[1] Local mode** (writes only `MEMWEAVE_MODE=local`) or **[2]** for an OpenAI-compatible provider.
2. Approve the project hooks under **Settings → Hooks** in Codex, then verify cross-session recall via `memweave_recall_context` and `memweave_get_source_turn`.
3. PowerShell management shortcuts (see [integrations/codex/README.md](integrations/codex/README.md)):

```powershell
& '.\Start MemWeave.cmd' -CheckOnly  # Verify environment and registration
& '.\Start MemWeave.cmd' -NoOpen     # Register without launching Codex
& '.\Start MemWeave.cmd' -Disable    # Stop service and unregister (keeps saved memory)
```

### 3. Start MemWeave Studio (Offline Demo Console)

One-click Studio scenario demos use `MEMWEAVE_MODE=fake` (no API keys required):

```powershell
# Windows PowerShell
$env:MEMWEAVE_MODE = 'fake'
.\.venv\Scripts\python.exe -m memweave --port 8000
```

```bash
# Linux / macOS
MEMWEAVE_MODE=fake .venv/bin/python -m memweave --port 8000
```

Open `http://127.0.0.1:8000/` for version chains, L1/L2 conflict inspection cards, one-click verbatim turn lookup, and read-only side-by-side comparison (`POST /api/v1/context/compare`).
- **OpenAPI Docs**: `http://127.0.0.1:8000/docs`
- **Streamable HTTP MCP**: `POST http://127.0.0.1:8000/mcp`

---

## Python Client SDK (Zero Extra Dependencies)

Synchronous `MemWeaveClient` and async `AsyncMemWeaveClient` reuse `httpx`:

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "Budget for Chengdu trip is 5000 RMB; prefer concise answers.")
    print(reply.text)
    client.consolidate()

    # One-call bounded L0-L3 context packet (0 obsolete leaks + verbatim turn_id citations)
    packet = client.recall_context(scope, "What is my current budget and answer style preference?", token_budget=1800)
    print(packet["formatted_context"])
```

---

## MCP v2 & Agent Ecosystem

MemWeave exposes **11 MCP tools** over both **Streamable HTTP (`POST /mcp`)** and **stdio (`memweave-mcp`)**, with optional `MEMWEAVE_DEFAULT_*` scope defaults and strict `MEMWEAVE_ALLOWED_TENANTS` enforcement.

| MCP Tool | Purpose |
| :--- | :--- |
| `memweave_recall_context` | **One-call L0–L3 context packet**: active state, observations, scenes & verbatim `[turn:<uuid>]` evidence within `token_budget` |
| `memweave_analyze_context_relations` | **Context-relation & two-tier conflict audit**: active state, version chains, and grounded L1 + optional L2 conflict clarifications |
| `memweave_get_entity_dossiers` | Read active provenance-verified Entity Dossiers (auto-purging stale dossiers) |
| `memweave_search_scenes` | Search cross-session grounded MemScenes and timelines with `source_turn_ids` |
| `memweave_search_memory` | Search visible memories (`current` / `as_of` / `history` and parallel multi-arm retrieval) |
| `memweave_search_turns` | Search verbatim task-scoped turns (`current` enforces superseded-turn guard & task isolation) |
| `memweave_get_task_state` | Read current task state and optimistic-lock `version` |
| `memweave_update_task_state` | CAS update of a task slot with `expected_version` & `source_turn_id` |
| `memweave_get_task_history` | Read full bi-temporal version evolution audit trail |
| `memweave_get_source_turn` | Read verbatim source turn by `turn_id` (cross-session within task, blocks cross-task access) |
| `memweave_ingest_agent_event` | Ingest sourced facts, decisions, or status events from external collaborating agents |

> **Lock-Free Multi-Window Setup**: Run one persistent `memweave --port 8000` server and connect IDE plugins to `http://127.0.0.1:8000/mcp`. For stdio-only clients, run `memweave-mcp` with `MEMWEAVE_SERVER_URL=http://127.0.0.1:8000` as a lock-free HTTP proxy bridge.

### Ready-to-Use Integrations & Framework Adapters

| Target | Path / Import | Capabilities |
| :--- | :--- | :--- |
| **Codex** | [`integrations/codex/`](integrations/codex/README.md) | Windows one-click launcher `Start MemWeave.cmd`, project hooks & loopback token |
| **Claude Code** | [`integrations/claude-code/`](integrations/claude-code/README.md) | HTTP `.mcp.json`, `stdio` proxy, fail-open `SessionStart`/`Stop` hooks, `SKILL.md` |
| **Cursor** | [`integrations/cursor/`](integrations/cursor/README.md) | `.cursor/mcp.json` + `.cursor/rules/memweave.mdc` |
| **Antigravity** | [`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md) | `plugin.json` + `mcp.json` + `skills/memweave-memory/SKILL.md` |
| **WPS Comate** | [`integrations/wps-comate/`](integrations/wps-comate/README.md) | `SKILL.md`, HTTP & `stdio` MCP configs & scenario samples |
| **LangGraph** | `memweave.integrations.MemWeaveLangGraphMemory` | Zero-heavy-dep adapter (`before_model` recall & `after_model` ingest) |
| **OpenAI Agents SDK** | `memweave.integrations.MemWeaveOpenAIAgentsToolkit` | Zero-heavy-dep tool definitions & dispatcher reusing `MemWeaveClient` |

---

## Production Configuration

### 1. Full Cloud Provider Mode (`MEMWEAVE_MODE=openai`)

Copy `.env.example` to `.env` (**never commit `.env`**):

```dotenv
MEMWEAVE_MODE=openai
CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-chat
CHAT_THINKING=disabled

CONSOLIDATION_BASE_URL=https://api.deepseek.com
CONSOLIDATION_API_KEY=<your-api-key>
CONSOLIDATION_MODEL=deepseek-chat
CONSOLIDATION_THINKING=disabled

EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_API_KEY=<your-embedding-key>
EMBEDDING_MODEL=text-embedding-v4

# Vector backend: qdrant (default) | sqlite_vec (SQLite only) | pgvector (PostgreSQL)
MEMWEAVE_VECTOR_BACKEND=qdrant
```

### 2. PostgreSQL 16 + `pgvector` Backend

```bash
pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
```

### 3. Auth, Tenant Allowlist & Profiles

```dotenv
MEMWEAVE_API_KEY=your-secret-token
MEMWEAVE_ALLOWED_TENANTS=default,team-a
```

Built-in profiles: `general`, `academic`, `coding`, `campus_service`, `project_collab` (or load custom JSON via `MEMWEAVE_PROFILE_PATH`).

---

## Testing & Repository Map

```bash
# Full test suite (set MEMWEAVE_TEST_PG_DSN to cover SQLite + PostgreSQL 16 parity)
pytest -q
```

Public benchmark sources: [LongMemEval](https://github.com/xiaowu0162/LongMemEval) · [LoCoMo](https://github.com/snap-research/locomo) · Full release history: [CHANGELOG.md](CHANGELOG.md).

```text
MemWeave/
├── src/memweave/
│   ├── agent/        # ChatAgent read-only follow-up, Prefix Cache & conflict clarifications
│   ├── api/          # FastAPI REST/SSE, side-by-side compare, Bearer auth & Streamable HTTP / stdio MCP v2
│   ├── core/         # Dual-granularity memory, Observer/Reflector, Planner, Listwise, elastic L3, neighbors & back-seeding
│   ├── storage/      # SQLite (FTS5 + sqlite-vec) & PostgreSQL 16 (GIN + pgvector) parity stores
│   ├── local_embed.py / local_rerank.py  # On-device CPU ONNX embeddings & optional reranker
│   ├── profiles/     # 5 built-in scenario profiles
│   ├── worker/       # Deterministic Sleep-Time Outbox consolidation & invalidation
│   ├── integrations/ # Zero-heavy-dep LangGraph & OpenAI Agents SDK adapters
│   ├── web/          # MemWeave Studio console
│   └── client.py     # Lightweight sync / async Python Client SDK
├── integrations/     # Codex / Claude Code / Cursor / Antigravity / WPS Comate packages
├── docs/             # Public guides (LOCAL_PRESETS.md / BENCHMARKS_V09.md)
├── tests/            # 1,147+ SQLite & PostgreSQL 16 automated contract & regression tests
└── eval/             # Evaluation runners and offline comparison tooling
```
