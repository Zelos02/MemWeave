<div align="center">

# MemWeave

**Grounded, Bi-Temporal Cross-Session Memory Engine with 0% Obsolete-Value Contamination**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.5.1-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-670%2B%20passed-16A34A.svg)](tests/)
[![LoCoMo-100](https://img.shields.io/badge/LoCoMo--100-88%25%20E2E%20%7C%2090%25%20Holdout-7C3AED.svg)](eval/v4_9_rebuild3_locomo100_report.md)
[![LongMemEval-S](https://img.shields.io/badge/LongMemEval--S%20(10--Q)-100%25%20(%2B40pp%20vs%20RAG)-059669.svg)](eval/v0_5_1_longmemeval30_stage1_report.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-10%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

*Zero Neo4j · Strict SQLite / PostgreSQL 16 Parity · 0% Obsolete-Value Leaks · Verbatim `turn_id` Auditing · ≤ 1,800 Mean Chat Tokens*

[Why MemWeave](#why-memweave) · [Architecture](#architecture) · [Benchmarks](#public-benchmarks) · [Quickstart](#quickstart) · [MCP v2 & Agent Ecosystem](#mcp-v2--agent-ecosystem) · [Production Setup](#production-configuration)

</div>

---

## Why MemWeave?

Long-horizon chat and coding agents break down in three predictable ways: **full-context prompts blow up latency and token bills**, **Naive-RAG injects superseded stale facts back into prompts**, and **multi-hop / multi-session evidence gets fragmented across turns**.

MemWeave does not retrain foundation models. Built on a **single authoritative SQLite / PostgreSQL 16 store**, it combines **L0–L3 elastic budget memory, bi-temporal version chains, zero-Neo4j 4-arm parallel retrieval, offline Grounded Entity Dossiers, and Session MemScenes**:

- **LoCoMo-100 End-to-End Reproducible Lead (Same `deepseek-flash` Non-Thinking Base · Frozen Judge 3.2)**:
  - **From-scratch deterministic rebuild: `88/100 (88.0%)`**, with untouched holdout **`conv-41` at `45/50 (90.0%)`** (**`+16.0pp` over Full-Context**, McNemar `p = 0.021`), unseen 86 questions **`90.7%`**, Cat 1 multi-hop **`90.5%`**, Cat 2 temporal & Cat 5 abstention both **`100%`**.
  - **Zero-rebuild retrieval comparison: `89/100 (89.0%)`**, unseen 86 **`91.9%`**, mean chat **`1,765 tokens`** (**47.3% cheaper** than Full-Context), TTFT P95 **`2.45 s`** (**4.4× faster** than Full-Context's `10.73 s`).
- **LongMemEval-S 7-Stratum Stratified Pilot (500-Turn Haystacks · `v0.5.1`)**:
  - **`10/10 (100.0%)`** vs Naive-RAG **`6/10 (60.0%)`** (**`+40.0pp`**, paired `4–0`), **`R@5 = 97.2%`**, **`100.0%` evidence injection hit rate**, **0 obsolete-value leaks**, and **100% across all 7 task strata** (`knowledge-update`, `multi-session`, `temporal-reasoning`, `single-session-user`, `single-session-assistant`, `single-session-preference`, `abstention`).
- **Offline Consolidation Cost Cut by 60.4%**:
  - Fast-path `ADD` for non-replacement facts, question-only turn skipping, opt-in cross-session batching for short sessions, automatic JSON bisection on malformed batches, and batched MemScene synthesis (`batch_sessions=5`).
  - `conv-26` from-scratch rebuild (419 turns): offline tokens cut from `308,219` → **`122,089` (-60.4%, `291.4 tok/turn`)**, LLM calls `158` → **`45` (-71.5%)**, maintaining `44/50 (88.0%)` Judge accuracy and **0 obsolete leaks**.
- **Drop-In MCP v2 & Coding Agent Ecosystem**:
  - **10 MCP tools** over Streamable HTTP (`POST /mcp`) and stdio (`memweave-mcp`), featuring one-call `memweave_recall_context`, `memweave_get_entity_dossiers`, `memweave_search_scenes`, `MEMWEAVE_DEFAULT_*` scope defaults, and lock-free `MEMWEAVE_SERVER_URL` HTTP proxy mode.
  - Ready-to-use plugins & rules for **Claude Code** (including fail-open `SessionStart`/`Stop` hooks), **Cursor**, **Antigravity**, plus zero-heavy-dep **LangGraph** and **OpenAI Agents SDK** adapters.

---

## Architecture

![MemWeave Architecture](docs/assets/architecture.png)

### Five Engineering Moats

| Pillar | Mechanism | Verified Behavior |
| :--- | :--- | :--- |
| **1. Zero Neo4j · Dual-Backend Parity** | Zero graph-DB operational overhead. Native **SQLite (WAL + FTS5 + embedded Qdrant)** and **PostgreSQL 16 (GIN `tsvector` + `pgvector` / remote Qdrant)** with identical storage contracts | **670+** automated tests passing across both backends in CI |
| **2. Zero-Online-LLM 4-Arm Retrieval + Single-Batch Rerank** | **Arm 1** Dense (`memories` + `turns` + `scenes` sharing 1 query embedding) · **Arm 2** BM25 lexical · **Arm 3** dual-entity intersection & speaker-balanced PPR · **Arm 4** bi-temporal spans `temporal_spans`; primary pool + graph + temporal + scenes scored in **one single Rerank call** | 0 extra online LLM / Embedding / Rerank roundtrips; assembly P95 **701.5 ms** |
| **3. Deterministic Sleep-Time Consolidation** | `temperature=0.0` `extract_batch` / `decide_batch`; atomic fact cap (`≤220` chars) + fast-path `ADD` + cross-session short-session batching + JSON bisection fallback; strict `UPDATE` on `task_state` / `preference` / explicit replacement | `conv-26` offline tokens **`-60.4%`**, calls **`-71.5%`**; false-superseded turns down **84%–91%** |
| **4. Grounded Entity Dossiers & MemScenes** | **Entity Dossiers** (`≤220 tok`/entity) and **MemScenes** (`batch_sessions=5`, `≤160 tok`/session, indexed in Qdrant & `pgvector`); multi-session aggregation queries inject up to 3 uncovered complementary scenes in the same Rerank batch | Strict `memory_ids` / `turn_refs` verification; automatic `dirty=1` invalidation on memory updates |
| **5. 0% Obsolete Contamination & L0–L3 Elastic Budget** | `current` mode enforces `inactive_superseded_guard` across memories, raw turns, graph, temporal spans, dossiers, and scenes; L0 core state, L1 prefix-cache-friendly recent window, L2 incremental summary, L3 archival evidence with multi-session budget parity | **0.0%** obsolete-value contamination; LoCoMo mean chat **1,765–1,787 tokens** (`≤1,800` redline) |

---

## Public Benchmarks

![MemWeave Public Benchmarks](docs/assets/benchmarks.png)

### 1. LoCoMo-100 Full & Holdout Progression (Same `deepseek-flash` Non-Thinking · Frozen Judge 3.2)

> Frozen 100 questions: `conv-26` (50 pilot) + `conv-41` (50 untouched holdout), including 86 previously unseen questions. Audit reports: [From-Scratch Rebuild](eval/v4_9_rebuild3_locomo100_report.md) · [Zero-Rebuild](eval/v4_9_zerorebuild_locomo100_report.md) · [Entity Dossiers](eval/v4_7_3_locomo100_report.md) · [MERGE Dual-Track](eval/v4_6_locomo100_report.md).

| Strategy / Milestone | All 100 Qs | Unseen 86 Qs | Holdout `conv-41` (50) | Cat 1 Multi-Hop | Cat 2 Temporal | Cat 5 Abstain | Injection Hit (75) | Mean Chat Tok | TTFT P95 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **MemWeave From-Scratch Rebuild (v0.4.9.1 baseline)** | **88/100 (88.0%)** | **78/86 (90.7%)** | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **70.9%** | **1,787.1** | **3.15 s** |
| **MemWeave Zero-Rebuild (v0.4.9 baseline)** | **89/100 (89.0%) ★** | **79/86 (91.9%) ★** | 42/50 (84.0%) | 18/21 (85.7%) | 19/20 (95.0%) | **21/21 (100%)** | 65.6% | **1,765.0** | **2.45 s ★** |
| MemWeave Entity Dossiers (v0.4.7.3) | 87/100 (87.0%) | 77/86 (89.5%) | 41/50 (82.0%) | 17/21 (81.0%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,706.0 | 2.58 s |
| MemWeave MERGE Dual-Track (v0.4.6) | 83/100 (83.0%) | 74/86 (86.0%) | 39/50 (78.0%) | 14/21 (66.7%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,607.5 | 2.83 s |
| Full-Context (same model) | 81/100 (81.0%) | 72/86 (83.7%) | 37/50 (74.0%) | 15/21 (71.4%) | 18/20 (90.0%) | 20/21 (95.2%) | 98.7% | 3,347.9 | 10.73 s |
| Naive-RAG (dense Top-K) | 70/100 (70.0%) | 64/86 (74.4%) | 33/50 (66.0%) | 5/21 (23.8%) | **20/20 (100%)** | 19/21 (90.5%) | 57.1% | 471.6 | 2.78 s |
| Recent-Truncate (sliding window) | 35/99 (35.4%) | 30/85 (35.3%) | 15/50 (30.0%) | 2/21 (9.5%) | 3/20 (15.0%) | 19/20 (95.0%) | 9.7% | 2,711.6 | 1.80 s |

### 2. LongMemEval-S Stratified Pilot & Offline Efficiency (`v0.5.0` → `v0.5.1`)

> Full audit reports: [LongMemEval-S Stage 1 (`v0.5.1`, 10/10)](eval/v0_5_1_longmemeval30_stage1_report.md) · [Stage 1 Baseline (`v0.5.0`, 8/10)](eval/v5_0_longmemeval30_stage1_v2_report.md) · [`conv-26` Offline Efficiency Audit](eval/v5_0_track1a_conv26_results.json).

| Benchmark / Metric | MemWeave v0.5.1 | Baseline | Key Takeaway |
| :--- | :---: | :---: | :--- |
| **LongMemEval-S Stratified Pilot (10 Qs · ~50 sessions/Q)** | **10/10 (100.0%) · Inj 100.0%** | Naive-RAG `6/10 (60.0%)` · R@5 `84.3%` | **`+40.0pp`** (paired `4–0`), **`R@5 = 97.2%`**, **0 obsolete leaks**, **7/7 task strata at 100%** |
| **LoCoMo `conv-26` Zero-Rebuild Regression (50 Qs)** | **46/50 (92.0%) · 1,743.4 tok** | v0.4.7.3 `46/50` · `≤1,800` redline | Cat 2 & Cat 5 both **`10/10`**, TTFT P95 **`2.86 s`**, offline `0 tok`, 0 leaks |
| **`conv-26` From-Scratch Offline Consolidation (419 turns)** | **122,089 tok (45 LLM calls)** | Pre-opt `308,219 tok` (`158` calls) | Offline tokens **`-60.4%`** (`291.4 tok/turn`), LLM calls **`-71.5%`**, Judge `44/50 (88.0%)`, 0 leaks |
| **LongMemEval-S Offline Synthesis (~48 sessions/Q)** | **~140.4k tok / Q** | Pre-opt ~260k tok / Q | Cross-session batching + `synthesize_scene_batch` (5 sessions/batch) cuts offline cost nearly in half |

---

## Quickstart

Requires **Python 3.11+**:

```bash
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
cp .env.example .env             # Windows: Copy-Item .env.example .env
python -m memweave --port 8000
```

Once running:
- **MemWeave Studio (White-Box Console)**: `http://127.0.0.1:8000/`
- **OpenAPI Docs**: `http://127.0.0.1:8000/docs`
- **Streamable HTTP MCP Endpoint**: `POST http://127.0.0.1:8000/mcp`

> Runs in `MEMWEAVE_MODE=fake` by default (built-in `FakeLLM` / `FakeEmbedding` / `FakeConsolidator` / `FakeCompactor`, with full offline dossiers & MemScenes) — **zero API keys required** to experience the full closed loop.

---

## Python Client SDK (Zero Extra Dependencies)

Synchronous `MemWeaveClient` and async `AsyncMemWeaveClient` reuse `httpx` with zero heavy dependencies:

```python
from memweave import MemWeaveClient, Scope

scope = Scope(user_id="u1", project_id="p1", task_id="t1", session_id="s1")

with MemWeaveClient("http://127.0.0.1:8000", api_key="") as client:
    reply = client.chat(scope, "Budget for Chengdu trip is 5000 RMB; prefer concise answers.")
    print(reply.text)
    client.consolidate()

    # One-call bounded L0-L3 context packet (0% obsolete leaks + verbatim turn_id citations)
    packet = client.recall_context(scope, "What is my current budget and answer style preference?", token_budget=1600)
    print(packet["formatted_context"])
```

---

## MCP v2 & Agent Ecosystem

MemWeave exposes **10 MCP tools** over both **Streamable HTTP (`POST /mcp`)** and **stdio (`memweave-mcp`)**, with optional default scope env vars (`MEMWEAVE_DEFAULT_TENANT_ID` / `USER_ID` / `PROJECT_ID` / `TASK_ID` / `SESSION_ID`; explicit tool args always override, and `MEMWEAVE_ALLOWED_TENANTS` is strictly enforced).

| MCP Tool | Purpose |
| :--- | :--- |
| `memweave_recall_context` | **One-call L0–L3 context packet**: task state, active memories, entity dossiers, complementary MemScenes & verbatim `turn_id`s within `token_budget` |
| `memweave_get_entity_dossiers` | Read active provenance-verified Entity Dossiers (auto-purging & marking stale dossiers dirty) |
| `memweave_search_scenes` | Search cross-session grounded MemScenes with `source_turn_ids` |
| `memweave_search_memory` | Search visible memories (`current` / `as_of` / `history`; set `joint=True` for full 4-arm retrieval) |
| `memweave_search_turns` | Search verbatim task-scoped turns (`current` enforces superseded-turn guard & task isolation) |
| `memweave_get_task_state` | Read current task state and optimistic-lock `version` |
| `memweave_update_task_state` | CAS update of a task slot with `expected_version` & `source_turn_id` |
| `memweave_get_task_history` | Read full version evolution audit trail |
| `memweave_get_source_turn` | Read verbatim source turn by `turn_id` (cross-session within task, blocks cross-task access) |
| `memweave_ingest_agent_event` | Ingest sourced facts, decisions, or status events from external collaborating agents |

> **Recommended Community Deployment (Zero Lock Contention)**: Start one persistent local server (`memweave --port 8000`) and point IDE plugins to `http://127.0.0.1:8000/mcp` so multi-window IDEs, Hooks, and Studio share one memory store cleanly while the background consolidation worker automatically refreshes Dossiers & MemScenes. For stdio-only clients, run `memweave-mcp` with `MEMWEAVE_SERVER_URL=http://127.0.0.1:8000` as a lock-free HTTP proxy bridge.

### Ready-to-Use Plugins & Framework Adapters

| Target | Path / Import | Capabilities |
| :--- | :--- | :--- |
| **Claude Code** | [`integrations/claude-code/`](integrations/claude-code/README.md) | HTTP `.mcp.json`, `mcp.stdio-proxy.json`, fail-open `SessionStart`/`Stop` hooks, `SKILL.md` |
| **Cursor** | [`integrations/cursor/`](integrations/cursor/README.md) | `.cursor/mcp.json` + `.cursor/rules/memweave.mdc` |
| **Antigravity** | [`integrations/antigravity-plugin/`](integrations/antigravity-plugin/README.md) | `plugin.json` + `mcp.json` + `skills/memweave-memory/SKILL.md` |
| **LangGraph** | `memweave.integrations.MemWeaveLangGraphMemory` | Zero-heavy-dep adapter (`before_model` recall & `after_model` ingest hooks) |
| **OpenAI Agents SDK** | `memweave.integrations.MemWeaveOpenAIAgentsToolkit` | Zero-heavy-dep tool definitions & dispatcher reusing `MemWeaveClient` |

---

## Production Configuration

### 1. Real LLM & Embedding Providers (DeepSeek / OpenAI-Compatible + DashScope)

Copy `.env.example` to `.env` and set `MEMWEAVE_MODE=openai` (**never commit `.env`**):

```dotenv
MEMWEAVE_MODE=openai
MEMWEAVE_ENABLE_ENTITY_GRAPH=true
MEMWEAVE_ENABLE_TEMPORAL_INDEX=true
MEMWEAVE_ENABLE_ENTITY_DOSSIERS=true
MEMWEAVE_ENABLE_SESSION_SCENES=true

CHAT_BASE_URL=https://api.deepseek.com
CHAT_API_KEY=<your-api-key>
CHAT_MODEL=deepseek-flash
# Set disabled for DeepSeek; leave empty for standard OpenAI-compatible gateways (e.g., OpenRouter/AgentRouter) to avoid 400 on non-standard fields
CHAT_THINKING=disabled

CONSOLIDATION_BASE_URL=https://api.deepseek.com
CONSOLIDATION_API_KEY=<your-api-key>
CONSOLIDATION_MODEL=deepseek-flash
CONSOLIDATION_THINKING=disabled

EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_API_KEY=<your-embedding-key>
EMBEDDING_MODEL=text-embedding-v4

# Optional reranker (leave blank to disable)
RERANK_BASE_URL=https://dashscope.aliyuncs.com/compatible-api/v1/reranks
RERANK_API_KEY=<your-rerank-key>
RERANK_MODEL=qwen3-rerank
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

Built-in profiles: `general`, `academic`, `coding` (or load custom JSON via `MEMWEAVE_PROFILE_PATH`).

---

## Testing & Verification

```bash
# Full test suite (set MEMWEAVE_TEST_PG_DSN to cover SQLite + PostgreSQL 16/pgvector parity)
pytest -q

# Zero-cost offline benchmark & fixture checks
python -m eval.phase3 --foreground-weight 1.0 --background-weight 0.1
python -m eval.phase4 --fixture
python -m eval.qa_cross_domain --fake
python -m eval.qa_live --fake
```

Public benchmark datasets:
- [LoCoMo](https://github.com/snap-research/locomo)
- [LongMemEval](https://github.com/xiaowu0162/LongMemEval)
