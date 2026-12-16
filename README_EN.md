<div align="center">

# MemWeave

### Local-First Decision History & Verbatim Provenance for Coding Agents

**Recover the latest correction across sessions · Revisit prior states with `as_of` · Verify exact words via `[turn:<uuid>]`**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.10.0-2055a0.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[Why MemWeave](#why-memweave) · [3-Minute Zero-Key Start](#three-minutes-zero-api-keys) · [Python Example](#verify-a-correction-with-python) · [Architecture & Egress](#architecture-and-retrieval-paths) · [Agent Integrations](#connect-your-coding-agents) · [Benchmarks & Cost](#historical-benchmarks-and-real-cost) · [Performance & Limits](#local-performance-and-deployment-boundaries)

</div>

> Yesterday your design session switched the build target from **`Coral`** to **`Jade`**. In a new session today, your coding agent should retrieve only **`Jade`** without stale contamination. When you need to audit what the project used last week, `as_of` should restore only **`Coral`**—and both answers trace straight back to the verbatim turns.

![Coral to Jade decision correction, concurrency guard and as_of audit](docs/assets/workflow_correction_en.png)

---

## Why MemWeave

Generic chat summaries and plain vector RAG break down in real software maintenance. MemWeave turns four recurring failure modes into verifiable database primitives:

| Engineering Failure Mode | Typical Memory / RAG Breakdown | MemWeave's Verifiable Mechanism |
| :--- | :--- | :--- |
| **Stale decisions pollute new sessions** | Semantic search surfaces superseded plans; the agent codes against obsolete rules | Versioned slot chains (`ADD / UPDATE / RETRACT`) + obsolete-source guard; `current` returns only active state |
| **No proof of why a choice was made** | Compressed summaries lose exact wording and effective timestamps | Append-only `turns` table with `[turn:<uuid>]` provenance, `get_source_turn` rechecks, and hard `as_of` time boundaries |
| **Silent concurrent overwrites** | Parallel sessions or retries overwrite newer decisions with stale writes | `expected_version` optimistic locks + source sequence watermarks; stale writes return `REJECTED_STALE` and write to the audit log |
| **Opaque privacy & hidden LLM bills** | Installing a memory layer silently uploads code or triggers paid extraction | Fully offline SQLite FTS5 BM25 by default (¥0 cost, 0 egress); run `memweave doctor --json` read-only to inspect sources, caches and egress before enabling models |

---

## Three Minutes, Zero API Keys

Start from the repository root in a clean **Python 3.11+** virtual environment. The core demo runs on CPU and single-file SQLite—**no model key, Docker or cloud account required** (for air-gapped installs, stage wheels and build tools first as described in [Contributing](CONTRIBUTING.md)):

```sh
python -m pip install -e .
python -B scripts/smoke_local.py --summary
memweave doctor
```

<details>
<summary><strong>Preview real 6-step output from <code>smoke_local.py --summary</code> (~9.5 s isolated, 0 network calls)</strong></summary>

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

> Omit `--summary` for structured JSON suitable for CI assertions. The smoke test sets `MEMWEAVE_MODE=local` inside a temporary directory and leaves your personal `.env` and databases untouched.

</details>

> [!NOTE]
> `memweave doctor` is strictly read-only (0 network calls, 0 file/DB writes, 0 credential leakage). With no `MEMWEAVE_MODE` configured, it reports the `fake` demo mode; set `MEMWEAVE_MODE=local` for offline SQLite retrieval. Pass `--json` to audit all 15 setting sources, budgets, outbound data scopes and read-only SQLite counts.

---

## Verify a Correction with Python

Start a loopback local service in an empty directory without personal configuration (the demo database stays in that folder):

```sh
# Bash / zsh
MEMWEAVE_MODE=local MEMWEAVE_SQLITE_PATH=pearl-demo.sqlite3 memweave --host 127.0.0.1 --port 8000
```

```powershell
# PowerShell
$env:MEMWEAVE_MODE = "local"
$env:MEMWEAVE_SQLITE_PATH = "pearl-demo.sqlite3"
memweave --host 127.0.0.1 --port 8000
```

Run the following script in a second terminal using the same virtual environment (executed verbatim against offline SQLite in [test_readme_examples_contract.py](tests/test_readme_examples_contract.py)):

```python
from uuid import uuid4
from memweave import MemWeaveClient

task = dict(user_id="dev", project_id="pearl", task_id=uuid4().hex, agent_id="codex")
write = dict(task, session_id="design")
read = dict(task, session_id="build")

with MemWeaveClient("http://127.0.0.1:8000") as client:
    first = client.ingest_agent_event(
        write, "pearlmarker uses Coral.", slot_key="pearl_build", value="Coral"
    )
    corrected = client.ingest_agent_event(
        write, "pearlmarker uses Jade.", slot_key="pearl_build", value="Jade",
        expected_version=1,
    )
    assert corrected["memory"]["version"] == 2

    packet = client.recall_context(read, "pearlmarker")
    current = packet["context_markdown"]
    assert "Jade" in current and "Coral" not in current
    ref = packet["citations"][0]["turn_id"]
    source = client.get_source_turn(read, ref)
    assert source["content"] == "pearlmarker uses Jade."
    print(current, source["content"], sep="\n")

    past = client.recall_context(
        read, "pearlmarker", query_mode="as_of", as_of=first["memory"]["valid_from"]
    )
    history = past["context_markdown"]
    assert "Coral" in history and "Jade" not in history
    print(history)
```

> [!IMPORTANT]
> **Mode boundary**: In `local` mode, MemWeave handles authoritative writes, versioning and retrieval while your application or coding agent generates the final reply. `client.chat(...)` and `client.consolidate()` are only available on `fake` / `openai` servers and return `503 local_mode_unsupported` in `local`. See the [preset guide](docs/LOCAL_PRESETS.md) for explicitly authorized cognitive consolidation.

---

## Architecture and Retrieval Paths

### Single Authoritative Store · Progressive Retrieval · Hard Guards

MemWeave keeps **immutable turns, FTS5 lexical indexes and optional `sqlite-vec` vectors** inside a single SQLite transaction, eliminating cross-store drift. Every candidate passes tenant/task scope isolation, obsolete-source filtering, hard `as_of` boundaries and bounded token packing before delivery.

![MemWeave v0.10.0 local-first bi-temporal auditable architecture](docs/assets/architecture_en.png)

### Choose a Retrieval Path by Privacy & Cost

All local presets are opt-in and require `MEMWEAVE_MODE=local` on SQLite. Since `v0.10.0`, the **MCP server, Python sync/async SDK and Codex Hook expand `MEMWEAVE_LOCAL_PRESET` identically**, so omitting SDK limits inherits the server preset cleanly:

| What You Need | `MEMWEAVE_LOCAL_PRESET` | Local Model Size | Data Egress & Cost |
| :--- | :--- | :---: | :--- |
| **Exact lookup for paths, commands, ticket IDs** | Empty or `local-fast` | `0 MB` | **100% offline** (SQLite FTS5 BM25, ¥0 model cost) |
| **Match rephrased engineering descriptions** | `local-hybrid` | `~135 MB` (E5) | **100% offline once cached** (calibrated lexical + CPU vector fusion) |
| **Synthesize clues across long multi-session threads** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **Explicit opt-in**: planner sends queries, selection sends candidate excerpts, consolidation sends authorized windows & prior facts |

> [!TIP]
> **Practical selection rule**: When your project context fits in a stable prompt prefix with high provider cache reuse, benchmark full text first. When history overflows the window, prefixes churn or stale decisions must stay strictly isolated, start with the zero-cost offline default / `local-hybrid` and inspect `data_egress` via `memweave doctor --json` before enabling model-assisted presets. See [docs/LOCAL_PRESETS.md](docs/LOCAL_PRESETS.md) for all 7 preset names, offline model caches and `V2 ↔ Compact` interval cursor details (in `cognitive-offline`, only retrieval is offline).

![Preset data-egress privacy matrix and unified three-surface contract](docs/assets/presets_egress_en.png)

---

## Connect Your Coding Agents

Attach MemWeave to your existing agent via MCP or project hooks without switching editors or runtimes:

| Client / Surface | Integration | Guide |
| :--- | :--- | :--- |
| **Codex** | Windows launcher ([Start MemWeave.cmd](<Start MemWeave.cmd>)) + isolated project DB + resilient Stop hook + MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | Native MCP (HTTP / stdio) + project memory instructions | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | MCP configuration + cross-session recall workflow | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | Packaged plugin bundle (synced to `v0.10.0`) | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
| **WPS Comate** | MCP tool integration guide | [integrations/wps-comate/README.md](integrations/wps-comate/README.md) |

The server also exposes [MemWeave Studio](http://127.0.0.1:8000/) (offline white-box console), [OpenAPI docs](http://127.0.0.1:8000/docs) and `POST /mcp`; run `memweave-mcp` for stdio transport. Both transports share **11 tools** and support MCP protocol dates `2026-07-28`, `2025-11-25`, `2025-06-18`, `2025-03-26` and `2024-11-05`.

<details>
<summary><strong>Expand all 11 MCP tools grouped by responsibility</strong></summary>

| Group | Tool Name | Purpose |
| :--- | :--- | :--- |
| **Recall & Analysis** | `memweave_recall_context` | Assemble a token-budgeted L0–L3 context packet (`context_markdown` + `citations`) with obsolete-source filtering |
| | `memweave_search_memory` | Search visible memories in `current`, `as_of` or `history` mode |
| | `memweave_search_turns` | Search verbatim raw turns in the same task across sessions |
| | `memweave_search_scenes` | Search cross-session MemScenes with `source_turn_ids` provenance |
| | `memweave_get_entity_dossiers` | Read active-verified entity dossiers, filtering stale profiles |
| | `memweave_analyze_context_relations` | Inspect task state, version chains, dossiers, scenes and two-tier conflict clarifications |
| **Writes & Locks** | `memweave_ingest_agent_event` | Record an agent event verbatim and store its versioned task fact or decision |
| | `memweave_get_task_state` | Read current task state and its optimistic-lock version |
| | `memweave_update_task_state` | Update a task slot using `expected_version` and an existing `source_turn_id` |
| **Audit & Provenance** | `memweave_get_source_turn` | Retrieve the verbatim source turn by `turn_id` across sessions in the same task |
| | `memweave_get_task_history` | Read the full task or slot audit trail, including rejected stale writes |

</details>

---

## Historical Benchmarks and Real Cost

> These are frozen `v0.9` evaluations (`v0.10.0` ran local engineering regression only without repeating cloud benchmarks). Each experiment shared a common reader and judge across arms; historical configurations differ from today's presets. See [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md) for full methodology, statistical intervals and limits.

### 1. LongMemEval-S · 50 Unseen Questions (100k-Token History)

| Base BM25 (Default) | Offline (¥0 Query LLM) | Full (E5 Dual Cognitive) | QueryOnly-4800 (¥0 Write) |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- `QueryOnly-4800` delivered all labeled turn-level evidence on **41/43** annotated questions (evidence coverage and answer accuracy are tracked separately).

> [!WARNING]
> **V09-Final Joint 100-Question Verdict: `FINAL_FAIL`**
> - Across 50 LongMemEval-S + 50 MemoryAgentBench questions, the preselected `Full` arm scored **59/100** (tied with `QueryOnly` at 59/100). `Full` scored **16/50** on MAB against a gate of 35 (23 ReDial recommendation items lacked the `entity2id.json` mapping and remained in the denominator), and produced **5 empty answers** above the limit of 2.
> - **Separate citation & time-boundary denominators**: `Full` produced 16/100 uncited answers; supplied citation IDs were **153/153** visible (**124/153** verbatim in source DB, **122/153** in delivered raw turns—visibility alone does not prove correctness). The longest history ran 4,558 `as_of` timestamps × 2 entry points (**9,116** checks; **15,486** total across all histories) with **0** future leaks at tested boundaries.

### 2. LoCoMo `conv-50` · 100 New Questions & Prefix-Cache Cost Reversal

| Strict Metric | T0 Full Text (23.6k tok) | T1 Early Query | T4 Full-E5 | T5 BGE (¥0 Write) |
| :--- | :---: | :---: | :---: | :---: |
| **Strict Correct / 100** | `79` | `68` | `72` | **`74`** |
| **Reader Input vs Full Text** | Baseline | `−94.86%` | `−78.53%` | **`−78.98%`** |

- Paired difference for `T5` vs `T0`: **`−5 [−13, +3] pp`** (95% CI). One conversation does not establish cross-project equivalence.
- **Caching can reverse the cost ranking**: On Bailian, prefix cache hits covered **98.87%** of full-text reader input. At observed usage, retrieval + answering per 100 questions cost an estimated **`¥0.885`** for `T5` vs **`¥0.233`** for `T0` (**`3.80×`**)—driven by the `Listwise Selector` taking **94.2%** of retrieval LLM spend with 0 cache hits. Conversely, holding outputs fixed and pricing all inputs as cache misses (low reuse or shifting prefixes), the `T5` upper bound (**`¥1.398`**) drops below the `T0` input-only floor (**`¥2.358`**). **Reader input savings alone do not guarantee a smaller bill.**

![Separate accuracy results, joint verdict and cost reversal with cache reuse](docs/assets/benchmarks_en.png)

---

## Local Performance and Deployment Boundaries

![Local SQLite engine benchmarks, 19.9 s zero-key onboarding breakdown and backend boundaries](docs/assets/performance_en.png)

| Area | Measured Results & Explicit Boundaries |
| :--- | :--- |
| **Single-Host Warm Latency** | CPU E5 hybrid + offline cognitive retrieval on 10k turns: Auto **`52.2 ms`**, MCP **`84.6 ms`** P95 (10 warm-ups, 80 runs each). A separate synthetic SQLite benchmark (3,600 active slots, 2,100 historical versions) measured **`43.8 ms`** P95 for prior-slot selection (8 warm-ups, 60 runs). Single-host measurements only—**not a concurrent QPS SLA**. |
| **Zero-Key Onboarding Timing** | Isolated clean checkout (pre-staged wheels, excluding first network download): venv + editable install + `memweave doctor` + 6-step smoke demo + live server SDK round-trip completed in **`19.934 s`** (≤ 180 s gate, 0 egress). |
| **Backend & Security Boundary** | `MEMWEAVE_MODE=local` and all 7 presets require **SQLite**; **PostgreSQL 16 + `pgvector`** runs in `fake` / `openai` server mode. Designed primarily for a trusted local machine with an isolated project DB—keep unauthenticated ports private, and bind identities to scopes with retention/erasure policies before shared multi-user deployment (see [SECURITY.md](SECURITY.md)). |
| **CI vs Local Suite Scope** | [Public GitHub Actions](.github/workflows/ci.yml) runs Python 3.11–3.13 basic SQLite/Qdrant, license/version parity and Docker PostgreSQL 16 + `pgvector` parity (57 explicit `postgres` cases). The extended `local-embed` suite with ONNX + `sqlite-vec` (`1,189` passed, BM25 `648/648` byte-identical) runs in local isolation. |

---

<div align="center">

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Apache-2.0 License](LICENSE)

</div>
