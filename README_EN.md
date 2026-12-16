<div align="center">

# MemWeave

**Zero Neo4j · Single-File SQLite · Verifiable Local-First Memory Engine for AI Agents**

*Hit **88.0%** on unseen 100k-token blind benchmarks with **0 write-time LLM calls** · Save **79%** reading tokens · **0** future leaks*

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.9.0-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-1%2C152%20passes-16A34A.svg)](tests/)
[![LongMemEval-S Blind](https://img.shields.io/badge/LongMemEval--S%20Blind-88.0%25%20%7C%200%20write%20LLM-059669.svg)](docs/BENCHMARKS_V09.md)
[![LoCoMo Blind](https://img.shields.io/badge/LoCoMo%20conv--50%20Blind-74%25%20%7C%20--79%25%20tok-7C3AED.svg)](docs/BENCHMARKS_V09.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

[Why MemWeave in 10s](#why-memweave-in-10-seconds) · [Architecture & 7 Presets](#architecture--7-opt-in-presets) · [v0.9.0 Blind Benchmarks](#v090-unseen-blind-benchmarks) · [On-Device Speed](#on-device-engine--dual-backend-speed) · [3-Min Quickstart](#3-minute-quickstart) · [MCP v2 & Ecosystem](#mcp-v2--agent-ecosystem)

</div>

---

## Why MemWeave in 10 Seconds

Adding long-term memory to AI agents usually hits four walls: **full-context prompts blow up bills and latency**, **naive RAG resurfaces superseded facts**, **summary-only memory drops verbatim evidence you can actually audit**, or **you end up maintaining Neo4j plus a separate vector server**.

MemWeave solves all four on a **single authoritative, local-first database**:

- **💰 Zero Write-Time LLM Cost, Still Near-SOTA on Blind Benchmarks**: No mandatory LLM extraction on every turn. `query-pro` / `query-pro-bge` make **0 write-time LLM calls**, yet hit **88.0%** on unseen 100k-token LongMemEval-S and **74/100 (75/100 format sensitivity, 94.9% of full-context)** on first-time-indexed LoCoMo `conv-50` while cutting reading tokens by **79%**.
- **🔍 Verbatim `[turn:<uuid>]` Provenance & Leak-Free Bi-Temporal Queries**: Every recalled fact, scene observation, and conflict warning binds to an authorized `turn_id` you can inspect verbatim. `current` suppresses superseded sources automatically; `as_of` recorded **0 future leaks across 9,116 historical checks**.
- **⚡ Single-File SQLite for Turns + FTS5 + Vectors (Faster Than Embedded Vector DBs)**: Optional `sqlite-vec` + CPU ONNX commits raw turns, full-text index, and embeddings in **one atomic SQLite transaction**—zero Neo4j, zero Docker, zero sidecar vector server. At 10k turns, Top-20 vector search takes **5.16 ms** (**27.3× faster** than Qdrant Local, **-74%** RAM at 50k). Ready for teams? Switch to **PostgreSQL 16 + `pgvector`** via one DSN.
- **🎛️ 7 Opt-In Presets — From Pure Offline BM25 to Full Dual-Granularity Cognition**: Runs 100% offline with zero API keys by default; set one `MEMWEAVE_LOCAL_PRESET=...` line to scale smoothly across long archives and short-turn chats.

### At a Glance: MemWeave vs. Common Approaches

| Dimension | Full Context | Naive Vector RAG | Heavy Graph / Write-Extract Systems | **MemWeave v0.9.0** |
| :--- | :---: | :---: | :---: | :---: |
| **Local Ops Overhead** | None | Vector DB | Often Neo4j + Vector Server | **Single-file SQLite (or 1-DSN PG16)** |
| **Write-Time LLM Bill** | $0 | $0 | High (LLM extraction on every batch) | **Optional $0 write (`query-pro*`), opt-in cognition** |
| **Stale / Superseded Protection** | Contradictions pile up | ❌ Resurfaces old values | Depends on extraction quality | **✅ Bi-temporal chains + automatic stale-source guard** |
| **Verbatim Audit Trail** | Raw dump | Fragmented | Summaries often drop exact quotes | **✅ Mandatory `[turn:<uuid>]` verbatim lookup** |
| **Point-in-Time `as_of` Safety** | No | No | Partial | **✅ 0 future leaks across 9,116 checks** |
| **Token Savings vs. Accuracy** | 0% savings | High savings, misses multi-hop | High savings | **✅ -78% to -79% input tokens at 94%–95% retention** |

---

## Architecture & 7 Opt-In Presets

![MemWeave v0.9.0 Architecture](docs/assets/architecture_en.png)

### Pick Your Preset (`MEMWEAVE_LOCAL_PRESET`)

Leaving `MEMWEAVE_LOCAL_PRESET` empty preserves plain offline SQLite FTS5 BM25 (100% backward compatible). Under `MEMWEAVE_MODE=local`, choose the tier that fits your latency and cost target—any individual env flag still overrides its preset (see [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md)):

| Your Scenario | Recommended Preset | Write LLM | Query LLM | Local Vector | Verified Highlight |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **Air-gapped / zero-key fastest setup** | `local-fast` | None | None | None | Pure SQLite FTS5 BM25, zero model weights |
| **Air-gapped + semantic recall** | `local-hybrid` | None | None | `e5-small` | Calibrated BM25 + E5, dates & chrono order; 0 cloud |
| **Long archives / coding sessions (0 write cost)** | **`query-pro`** | **None** | Yes | `e5-small` | 4,800 budget + Planner/Listwise + Elastic L3 + `±1` window (**88.0%** LME blind) |
| **Short-turn chats / strong paraphrase recall** | **`query-pro-bge`** | **None** | Yes | **`BAAI/bge-m3`** | **74/100** on LoCoMo `conv-50` (75/100 sens.), **-79%** input, S1 miss only `5/78` |
| **High-QPS recall (<100ms, 0 query LLM)** | `cognitive-offline` | Yes | **None** | `e5-small` | Observer V2 + Reflector + Back-Seeding (**82.0%** LME blind) |
| **135 MB CPU + multi-hop & state updates** | **`cognitive-full`** | Yes | Yes | `e5-small` | **86.0%** LME blind; ties full-context (**9/16**) on `conv-50` multi-hop |
| **Ultra-low-cost consolidation experiment** | `cognitive-compact` | Low (-57%) | Yes | `e5-small` | Compact windowing (experimental; did not pass LoCoMo non-inferiority) |

---

## `v0.9.0` Unseen Blind Benchmarks

> All results come from **locked-code, anonymous blind-judged runs with zero retries and full authoritative-DB source checks**. See [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md) and [CHANGELOG.md](CHANGELOG.md) for confidence intervals, funnel breakdowns, costs, and caveats.

![MemWeave v0.9.0 Blind Benchmarks](docs/assets/benchmarks_en.png)

### 1. LongMemEval-S 50-Q Zero-Overlap Unseen Blind (100k-Token Archives)

| Track | Blind Accuracy | vs Default Base | Write LLM | Audit Highlights |
| :--- | :---: | :---: | :---: | :--- |
| `No-Memory` (lower bound) | 2.0% (1/50) | — | None | — |
| `Base-MCP` (default BM25) | 30.0% (15/50) | Baseline | None | — |
| `V09-Offline-MCP` (0 query LLM) | **82.0% (41/50)** | **+52.0 pp** | Paid | 0 query-time LLM calls |
| `V09-Full-MCP` (E5 cognitive) | **86.0% (43/50)** | **+56.0 pp** | Paid | 153/153 visible citations · 9,116 `as_of` checks, 0 leaks |
| **`V09-QueryOnly-4800-MCP`** | **88.0% (44/50)** | **+58.0 pp** | **None** | 41/43 strong-label verbatim (`S2=0, S3=0`) · 9/9 updates |

### 2. LoCoMo `conv-50` First-Indexed 100-Q Zero-Code-Change Blind (22.7k Short-Turn Chat)

| Track | Strict Score | Format Sensitivity¹ | Cat 1 Multi-Hop | Cat 5 Abstain | Input Savings | Write LLM |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `T0 Full-Context` (22.7k full text) | 79/100 | 79/100 | 9/16 | 19/22 (86.4%) | 0.0% | None |
| `T1 R4-QueryPro` (pre-elastic) | 68/100 | 69/100 | 5/16 | 20/22 (90.9%) | 94.9% | None |
| **`T4 U-Full-E5` (135 MB cognitive)** | **72/100** | **75/100** | **9/16** | **20/22 (90.9%)** | **78.5%** | Paid |
| **`T5 U-QueryPro-BGE` (0-write BGE)** | **74/100** | **75/100** | 8/16 | **20/22 (90.9%)** | **79.0%** | **None** |

> ¹ Strict scoring penalizes semantically verified answers with visible UUIDs that missed outer brackets; normalizing brackets puts both `T4` and `T5` at **75/100 (94.9% of full-context)**. Across 3 conversations (`conv-43/47/49`, 100 Q natural distribution), `U-Full-E5` tied `Full-Context` at **78/100** and `U-QueryPro-BGE` scored **77/100**.
>
> **Transparent Scope**: Same-run `Full-Context` is our primary anchor (cross-project leaderboards vary in reader models and judges). On MemoryAgentBench, 23 ReDial items require external movie entity IDs absent from dialogue text, yielding `0/23` across all tracks under general QA judging—see [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md).

---

## On-Device Engine & Dual-Backend Speed

![MemWeave v0.9.0 On-Device Performance](docs/assets/performance_en.png)

| Engineering Metric | Measured Result | Baseline Comparison |
| :--- | :---: | :--- |
| **`sqlite-vec` 384-d E5 Top-20 Hot P95** | 1k **1.35 ms** · 10k **5.16 ms** · 50k **24.72 ms** | **11.4× / 27.3× / 27.1×** faster than Qdrant Local; **100%** Exact Top-20 match |
| **50k RAM & Disk Footprint** | **131.9 MiB** RAM · **86.1 MiB** disk | Qdrant Local: 514.8 MiB RAM / 200.0 MiB disk (**-74%** RAM) |
| **10k-Turn Hybrid Hot Recall P95** | Auto hook **52.2 ms** · MCP **84.6 ms** | Includes scope guards, stale-source filtering & elastic packing |
| **3,600-Fact `_slots_v2` / Stale Filter P95** | **43.8 ms** (SQLite / PG16 1,000-batch **0 diff**) | Down from 31.19 s (**712× speedup**) |
| **Dual-Backend Automated Test Suite** | **1,152 passed** (0 failed, 0 skipped) | SQLite + Docker PostgreSQL 16.16 parity |

---

## 3-Minute Quickstart

### Option 1: Local Mode + One-Line Preset (Recommended)

Requires **Python 3.11+**. Base install runs offline SQLite FTS5 BM25; add `.[local-embed]` for in-DB CPU ONNX vectors and advanced presets:

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"

# Optional: enable sqlite-vec + CPU ONNX embeddings (E5 / BGE-M3)
.venv/bin/python -m pip install -e ".[local-embed]"
```

Configure in `.env` or environment variables (omit `MEMWEAVE_LOCAL_PRESET` to keep plain BM25):

```dotenv
MEMWEAVE_MODE=local
# Options: local-fast | local-hybrid | query-pro | query-pro-bge | cognitive-offline | cognitive-full | cognitive-compact
MEMWEAVE_LOCAL_PRESET=query-pro

# Required only for query-pro* / cognitive-* presets; local-fast & local-hybrid run 100% offline with zero keys
CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-chat
```

See [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md) for offline model cache setup and rollback steps.

### Option 2: Windows One-Click Setup for Codex

No GPU, Docker, or vector server needed. Double-click [`Start MemWeave.cmd`](<Start MemWeave.cmd>) to register the loopback service and project hooks (details in [integrations/codex/README.md](integrations/codex/README.md)):

```powershell
& '.\Start MemWeave.cmd' -CheckOnly  # Check setup & registration
& '.\Start MemWeave.cmd' -NoOpen     # Register without opening Codex
& '.\Start MemWeave.cmd' -Disable    # Stop service & unregister (keeps saved memory)
```

### Option 3: MemWeave Studio (Offline Demo Console)

```bash
# Linux / macOS (Windows PowerShell: $env:MEMWEAVE_MODE='fake'; .\.venv\Scripts\python.exe -m memweave --port 8000)
MEMWEAVE_MODE=fake .venv/bin/python -m memweave --port 8000
```

Open `http://127.0.0.1:8000/` for version chains, L1/L2 conflict cards, one-click verbatim lookup, and side-by-side comparison.
- **OpenAPI Docs**: `http://127.0.0.1:8000/docs` · **HTTP MCP**: `POST http://127.0.0.1:8000/mcp`

### Python Client SDK (Zero Extra Heavy Dependencies)

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "Budget for Chengdu trip is 5000 RMB; prefer concise answers.")
    client.consolidate()

    # One-call bounded L0-L3 context packet (0 stale leaks + [turn:<uuid>] provenance)
    packet = client.recall_context(scope, "What is my current budget and answer style preference?", token_budget=1800)
    print(packet["formatted_context"])
```

---

## MCP v2 & Agent Ecosystem

Exposes **11 MCP tools** over both **Streamable HTTP (`POST /mcp`)** and **stdio (`memweave-mcp`)**, with optional `MEMWEAVE_DEFAULT_*` scope defaults and strict `MEMWEAVE_ALLOWED_TENANTS` allowlists.

| MCP Tool | Purpose |
| :--- | :--- |
| `memweave_recall_context` | **One-call L0–L3 context packet**: active state, observations & verbatim `[turn:<uuid>]` evidence within `token_budget` |
| `memweave_get_source_turn` | Read verbatim source turn by `turn_id` (cross-session within task; blocks cross-task access) |
| `memweave_analyze_context_relations` | Context-relation & two-tier L1 + optional L2 conflict/prerequisite audit |
| `memweave_search_memory` / `memweave_search_turns` | Search visible memories or turns under `current` / `as_of` / `history` |
| `memweave_get_entity_dossiers` / `memweave_search_scenes` | Read provenance-verified Entity Dossiers, MemScenes & global timelines |
| `memweave_get_task_state` / `memweave_update_task_state` / `memweave_get_task_history` | Task state read, optimistic-lock CAS update & bi-temporal evolution chain |
| `memweave_ingest_agent_event` | Ingest sourced facts, decisions, or status events from collaborating agents |

| Target | Path / Import | Capabilities |
| :--- | :--- | :--- |
| **Codex** | [`integrations/codex/`](integrations/codex/README.md) | Windows one-click launcher + project hooks + loopback token |
| **Claude Code** | [`integrations/claude-code/`](integrations/claude-code/README.md) | HTTP `.mcp.json`, `stdio` proxy, fail-open hooks, `SKILL.md` |
| **Cursor** | [`integrations/cursor/`](integrations/cursor/README.md) | `.cursor/mcp.json` + `.cursor/rules/memweave.mdc` |
| **Antigravity** | [`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md) | `plugin.json` (`v0.9.0`) + `mcp.json` + `SKILL.md` |
| **WPS Comate** | [`integrations/wps-comate/`](integrations/wps-comate/README.md) | `SKILL.md`, HTTP & `stdio` configs & scenario samples |
| **LangGraph / OpenAI Agents SDK** | `memweave.integrations` | Zero-heavy-dep framework adapters |

---

## Production Setup & Testing

### PostgreSQL 16 + `pgvector` & Security Controls

```bash
pip install -e ".[dev,postgres]"
docker compose -f docker-compose.postgres.yml up -d
```

```dotenv
MEMWEAVE_POSTGRES_DSN=postgresql://memweave:memweave-local@127.0.0.1:5432/memweave
MEMWEAVE_POSTGRES_SCHEMA=public
MEMWEAVE_VECTOR_BACKEND=pgvector
MEMWEAVE_API_KEY=your-secret-token          # Constant-time Bearer auth for /api/v1/* & /mcp
MEMWEAVE_ALLOWED_TENANTS=default,team-a     # Rejects tenants outside allowlist
```

```bash
# Full test suite (set MEMWEAVE_TEST_PG_DSN to cover SQLite + PostgreSQL 16 parity)
pytest -q
```

Public benchmark sources: [LongMemEval](https://github.com/xiaowu0162/LongMemEval) · [LoCoMo](https://github.com/snap-research/locomo) · Full release history: [CHANGELOG.md](CHANGELOG.md)
