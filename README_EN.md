<div align="center">

# MemWeave

**Grounded, Bi-Temporal Cross-Session Memory Engine with 0% Obsolete-Value Contamination**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.5.4-1D4ED8.svg)](pyproject.toml)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-0D9488.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/SQLite%20%2B%20PG16-678%2B%20passed-16A34A.svg)](tests/)
[![LoCoMo-100](https://img.shields.io/badge/LoCoMo--100-90%25%20All--100%20%7C%2090%25%20Holdout%20%7C%201670%20tok-7C3AED.svg)](eval/v0_5_4_clean_online_locomo100_report.md)
[![LongMemEval-S](https://img.shields.io/badge/LongMemEval--S%20(40--Q)-87.5%25%20(%2B22.5pp%20%7C%2090%25%20Holdout)-059669.svg)](eval/v0_5_3_longmemeval40_report.md)
[![MCP v2](https://img.shields.io/badge/MCP%20v2-10%20Tools%20%C2%B7%20HTTP%20%26%20stdio-D97706.svg)](src/memweave/api/mcp_server.py)

*Zero Neo4j · Strict SQLite / PostgreSQL 16 Parity · 0% Obsolete-Value Leaks · Verbatim `turn_id` Auditing · ≤ 1,800 Mean Chat Tokens*

[Why MemWeave](#why-memweave) · [Architecture](#architecture) · [Benchmarks](#public-benchmarks) · [Quickstart](#quickstart) · [MCP v2 & Agent Ecosystem](#mcp-v2--agent-ecosystem) · [Production Setup](#production-configuration)

</div>

---

## Why MemWeave?

Long-horizon chat and coding agents break down in three predictable ways: **full-context prompts blow up latency and token bills**, **Naive-RAG injects superseded stale facts back into prompts**, and **multi-hop / multi-session evidence gets fragmented across turns**.

MemWeave does not retrain foundation models. Built on a **single authoritative SQLite / PostgreSQL 16 store**, it combines **L0–L3 elastic budget memory, bi-temporal version chains, zero-Neo4j 4-arm parallel retrieval, offline Grounded Entity Dossiers, and Session MemScenes**:

- **LoCoMo-100 All-Column Best (`v0.5.4` · Same `deepseek-flash` Non-Thinking Base · Frozen Judge 3.2)**:
  - **`v0.5.4` clean-DB online (11/11 gates PASS)**: **`90/100 (90.0%)`** (`Maj@3` verified `90/100`), unseen 86 **`79/86 (91.9%)`**, untouched holdout **`conv-41` at `45/50 (90.0%)`** (`+16.0pp` over Full-Context), Cat 1 **`19/21 (90.5%)`**, Cat 2 **`20/20 (100%)`**, Cat 4 **`18/20 (90.0%)`**, Cat 5 **`21/21 (100%)`**, injection hit **`72.4%`**, mean chat cut to **`1,669.9 tokens`** (`-110.6 tok` vs `v0.5.3`), **0 leaks**.
  - **`v0.5.4` end-to-end from-scratch rebuild**: **`88/100 (88.0%)`** (`Maj@3` verified `88/100`), all-time high **`73.1%` injection hit**, all-time low **`1,657.5` mean chat tokens**, **`734 ms` assembly P95**, and total end-to-end DeepSeek bill slashed **`-38.0%`** (`644k` vs `1,038k` in `v0.4.9.1`), **0 leaks**.
- **LongMemEval-S 40-Question Stratified Benchmark (500-Turn Haystacks · `v0.5.3` / `v0.5.4` guardrail)**:
  - **10-Q brand-new unseen blind holdout (Stage 3, 0 overlap): `9/10 (90.0%)`** on both `v0.5.3` and `v0.5.4` vs Naive-RAG **`8/10 (80.0%)`** (`+10.0pp`, **0 obsolete leaks**, 6/7 strata at `100%`).
  - **Combined 40 questions**: `v0.5.3` **`35/40 (87.5%, Wilson 95% CI 73.9%–94.5%)`** vs Naive-RAG **`26/40 (65.0%)`** (**`+22.5pp`**, paired **`10–1`**, McNemar exact **`p = 0.0117`**), `R@5 = 94.6%`, `96.2%` injection hit, **0 leaks**; `v0.5.4` online guardrail **`34/40 (85.0%, +20.0pp vs Naive-RAG, 0 leaks)`**.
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

> Frozen 100 questions: `conv-26` (50 pilot) + `conv-41` (50 untouched holdout), including 86 previously unseen questions. Audit reports: [`v0.5.4` Clean-DB Online (90/100)](eval/v0_5_4_clean_online_locomo100_report.md) · [`v0.5.4` From-Scratch Rebuild (88/100 · 73.1% Inj · 644k bill)](eval/v0_5_4_rebuild_locomo100_report.md) · [`v0.5.3` Zero-Rebuild Guardrail](eval/v0_5_3_zerorebuild_locomo100_report.md) · [`v0.5.2` Zero-Rebuild](eval/v0_5_1_zerorebuild_locomo100_report.md) · [`v0.4.9.1` From-Scratch Rebuild](eval/v4_9_rebuild3_locomo100_report.md) · [Zero-Rebuild Baseline](eval/v4_9_zerorebuild_locomo100_report.md).

| Strategy / Milestone | All 100 Qs | Unseen 86 Qs | Holdout `conv-41` (50) | Cat 1 Multi-Hop | Cat 2 Temporal | Cat 5 Abstain | Injection Hit (75) | Mean Chat Tok | TTFT P95 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **MemWeave v0.5.4 (Clean-DB Online)** | **90/100 (90.0%) ★** | **79/86 (91.9%) ★** | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **72.4%** | **1,669.9** | 2.84 s |
| **MemWeave v0.5.4 (From-Scratch Rebuild)** | **88/100 (88.0%)** | 77/86 (89.5%) | 44/50 (88.0%) | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | **73.1% ★** | **1,657.5 ★** | **2.74 s** |
| MemWeave Zero-Rebuild (v0.5.3 guardrail) | 87/100 (87.0%) | 77/86 (89.5%) | 41/50 (82.0%) | 17/21 (81.0%) | **20/20 (100%)** | **21/21 (100%)** | 65.6% | 1,780.5 | 2.69 s |
| MemWeave Zero-Rebuild (v0.5.2 pipeline) | 89/100 (89.0%) | **79/86 (91.9%) ★** | 43/50 (86.0%) | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | 65.6% | 1,778.2 | 1.93 s P50¹ |
| MemWeave From-Scratch Rebuild (v0.4.9.1 baseline) | 88/100 (88.0%) | 78/86 (90.7%) | **45/50 (90.0%) ★** | **19/21 (90.5%) ★** | **20/20 (100%)** | **21/21 (100%)** | 70.9% | 1,787.1 | 3.15 s |
| MemWeave Zero-Rebuild Baseline (v0.4.9) | 89/100 (89.0%) | **79/86 (91.9%) ★** | 42/50 (84.0%) | 18/21 (85.7%) | 19/20 (95.0%) | **21/21 (100%)** | 65.6% | 1,765.0 | **2.45 s ★** |
| MemWeave Entity Dossiers (v0.4.7.3) | 87/100 (87.0%) | 77/86 (89.5%) | 41/50 (82.0%) | 17/21 (81.0%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,706.0 | 2.58 s |
| MemWeave MERGE Dual-Track (v0.4.6) | 83/100 (83.0%) | 74/86 (86.0%) | 39/50 (78.0%) | 14/21 (66.7%) | **20/20 (100%)** | **21/21 (100%)** | 63.0% | 1,607.5 | 2.83 s |
| Full-Context (same model) | 81/100 (81.0%) | 72/86 (83.7%) | 37/50 (74.0%) | 15/21 (71.4%) | 18/20 (90.0%) | 20/21 (95.2%) | 98.7% | 3,347.9 | 10.73 s |
| Naive-RAG (dense Top-K) | 70/100 (70.0%) | 64/86 (74.4%) | 33/50 (66.0%) | 5/21 (23.8%) | **20/20 (100%)** | 19/21 (90.5%) | 57.1% | 471.6 | 2.78 s |
| Recent-Truncate (sliding window) | 35/99 (35.4%) | 30/85 (35.3%) | 15/50 (30.0%) | 2/21 (9.5%) | 3/20 (15.0%) | 19/20 (95.0%) | 9.7% | 2,711.6 | 1.80 s |

> ¹ **`v0.5.4` Upgrades & `Maj@3` Verification**: Zero-rebuild runs (`v0.4.9`–`v0.5.3`) reused the legacy `v4.6` DB where 7 gold turns were falsely suppressed (`65.6%` injection). On clean authority DBs, `v0.5.4` adds **query-conditioned slim read instructions, confident direct answer for simple single-event date queries, and zero-token reply-first neighbor ordering for question anchors** — hitting **`90/100` (`11/11` gates PASS, `Maj@3` = `90/100`)** at **`1,669.9 tok`**, and **`88/100` (`73.1%` injection hit, `1,657.5 tok`, `734 ms` assembly P95, `-38%` end-to-end rebuild bill at `644k` tokens)** from scratch.

### 2. LongMemEval-S 40-Question Benchmark (incl. 10-Q Unseen Holdout) & Offline Efficiency (`v0.5.3` / `v0.5.4`)

> Full audit reports: [40-Q Combined Report (`v0.5.3`, 35/40)](eval/v0_5_3_longmemeval40_report.md) · [`v0.5.4` 40-Q Online Guardrail (34/40 · Holdout 9/10)](eval/v0_5_4_longmemeval40_report.md) · [10-Q Unseen Blind Holdout (`9/10`)](eval/v0_5_3_longmemeval_holdout10_report.md) · [30-Q Online Retest (`26/30`)](eval/v0_5_3_longmemeval30_report.md) · [30-Q `v0.5.2` Blind Baseline (`24/30`)](eval/v0_5_2_longmemeval30_report.md).

| Benchmark / Metric | MemWeave v0.5.3 | Baseline | Key Takeaway |
| :--- | :---: | :---: | :--- |
| **LongMemEval-S 10-Q Unseen Blind Holdout (0 overlap)** | **9/10 (90.0%) · TTFT P95 2.69 s** | Naive-RAG `8/10 (80.0%)` | Zero-overfitting proof: **6/7 strata at 100%** (`knowledge-update`, `multi-session`, `temporal`, `user`, `assistant`, `preference`), **0 leaks** |
| **LongMemEval-S 30-Q Online Retest (Stage 1+2)** | **26/30 (86.7%) · Paired 8–0** | Naive-RAG `18/30 (60.0%)` · `v0.5.2` `24/30` | **`+6.7pp`** over `v0.5.2`, **`+26.7pp`** over Naive-RAG (**`p = 0.0078`**), **0 leaks** |
| **LongMemEval-S Combined 40 Qs (7 strata)** | **35/40 (87.5%) · R@5 94.6%** | Naive-RAG `26/40 (65.0%)` · R@5 `81.6%` | **`+22.5pp`** (paired **`10–1`**, McNemar **`p = 0.0117`**), **`96.2%` injection hit**, **0 leaks** |
| ↳ `temporal` (8) / `multi-session` (8) / `preference` (3) | **8/8 (100%)** / **6/8 (75%)** / **3/3 (100%)** | Naive-RAG `5/8 (62%)` / `2/8 (25%)` / `1/3 (33%)` | **`+38pp`** temporal · **`+50pp`** multi-session · **`+67pp`** preference; `knowledge-update` **`7/8 (88%)`** |
| **`conv-26` From-Scratch Offline Consolidation (419 turns)** | **122,089 tok (45 LLM calls)** | Pre-opt `308,219 tok` (`158` calls) | Offline tokens **`-60.4%`** (`291.4 tok/turn`), LLM calls **`-71.5%`**, Judge `44/50 (88.0%)`, 0 leaks |

> **`v0.5.3` Zero-Bloat Online Upgrades**: (1) **Sentence-aligned query-centered L3 turn truncation** (replaces middle-excision head+tail cuts for both English & Chinese, +0 tok); (2) **Compact conflict-recency rule** (~9 tok preferring the latest date when dated records conflict). Controlled ablation confirmed global chronological L3 reordering regresses relevance anchoring, so Rerank ordering is preserved.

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
