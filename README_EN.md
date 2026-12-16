<div align="center">

# MemWeave

### Local-First Decision History & Verbatim Provenance for Coding Agents

**Share project decisions across clients · Flag stale code anchors (`NEEDS_REVERIFY`) · Revisit history via `as_of` & `[turn:<uuid>]`**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.11.0-2055a0.svg)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[Why MemWeave](#why-memweave) · [3-Minute Zero-Key Start](#three-minutes-zero-api-keys) · [Architecture & Egress](#architecture-and-retrieval-paths) · [Agent Integrations](#connect-your-coding-agents) · [Benchmarks & Cost](#historical-benchmarks-and-real-cost) · [Performance & Limits](#local-performance-and-deployment-boundaries)

</div>

> Yesterday in Antigravity you switched the build target from **`Coral`** to **`Jade`** and anchored it to `src/build.py`. Opening Codex today, your agent retrieves only **`Jade`** (and flags `NEEDS_REVERIFY` if `src/build.py` later changed). Need to audit last week's choice? `as_of` restores only **`Coral`**, with both answers tracing straight back to verbatim turns.

![Coral to Jade decision correction, concurrency guard and as_of audit](docs/assets/workflow_correction_en.png)

---

## Why MemWeave

Generic chat summaries and plain vector RAG break down in real software maintenance. MemWeave turns four recurring failure modes into verifiable database primitives:

| Engineering Failure Mode | Typical Memory / RAG Breakdown | MemWeave's Verifiable Mechanism |
| :--- | :--- | :--- |
| **Stale decisions pollute new sessions** | Semantic search surfaces superseded plans; the agent codes against obsolete rules | Versioned slot chains (`ADD / UPDATE / RETRACT`) + obsolete-source guard; `current` returns active state and flags superseded assertions by slot |
| **Code changes outdate old memories** | Decisions drift after refactoring while the agent treats outdated assumptions as truth | Decisions anchor to `commit_sha` and relative paths; changed files deterministically surface `NEEDS_REVERIFY` without running server-side Git |
| **No proof of who decided what & when** | Compressed summaries lose exact wording, source identity and effective timestamps | Append-only `turns` table separates `human_confirmed` vs `assistant_checkpoint` provenance with `[turn:<uuid>]` rechecks and hard `as_of` boundaries |
| **Silent overwrites & opaque privacy** | Parallel agents overwrite newer choices, or tools silently upload code and burn tokens | `expected_version` locks + transactional `external_event_id` idempotency; 100% offline SQLite BM25 by default with read-only `memweave doctor --json` |

---

## Three Minutes, Zero API Keys

Activate a **Python 3.11+** virtual environment in the MemWeave checkout and run `python -m pip install -e .` (CPU + SQLite only; see [Contributing](CONTRIBUTING.md) for air-gapped wheelhouse installs).

**Pick the workflow that matches how you work (the first three require zero integration code):**

| Your Goal | Recommended Path | Manual Server Needed? |
| :--- | :--- | :---: |
| **Give Codex / Antigravity / Cursor shared project memory** | [1. Zero-server MCP & `memweave init`](#1-share-a-project-between-codex--antigravity-no-manual-server) | **No** |
| **Embed local memory directly in your Python agent or script** | [2. Three-line embedded `MemWeaveClient.local`](#2-embed-local-memory-in-three-lines-no-http-port) | **No** |
| **Audit recorded decisions and stale code anchors from CLI** | [3. `memweave decisions` & `doctor` checks](#3-review-project-decisions-and-egress-from-the-terminal) | **No** |
| **Explore recall, versioning and conflicts in a web UI** | [4. MemWeave Studio console](#4-explore-memweave-studio-in-the-browser) | Single `memweave` |

### 1. Share a Project Between Codex ↔ Antigravity (No Manual Server)

1. Change into your **target project root** (make sure `memweave-mcp` is on `PATH` for both clients).
2. Preview the isolated database and client registrations first, then apply:

```sh
memweave init .
memweave init . --apply
```

- `--apply` safely merges `.codex/config.toml` and `.antigravity/mcp.json` (preserving unrelated MCP servers and rejecting conflicting registrations). Import the JSON into your [Antigravity MCP settings](integrations/antigravity-plugin/README.md) if required and reload both clients; keep machine-specific paths local.
- For hosts that start in the project root, paste this 5-line snippet to run `memweave-mcp --project . --agent-id antigravity` over stdio (swap `antigravity` for `codex` or `cursor` on the other host):

```json
{
  "mcpServers": {
    "memweave": {"command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]}
  }
}
```

> [!NOTE]
> **How zero-server sharing works**: Pointing both clients at the same resolved project directory shares one isolated SQLite store. `memweave-mcp --project .` reuses a verified local project daemon if running, or opens the SQLite WAL database directly—no separate terminal required. On Windows, you can also double-click [Start MemWeave.cmd](<Start MemWeave.cmd>) for the Codex launcher.

### 2. Embed Local Memory in Three Lines (No HTTP Port)

Building your own Python agent or script? No need to run a separate FastAPI server—run the first 3 lines in an empty directory to query a local store, or run the full example below (executed verbatim offline in [test_readme_examples_contract.py](tests/test_readme_examples_contract.py)) to trace **Coral → Jade corrections, idempotent retries, `needs_reverify` on `src/build.py` changes, `get_source_turn` rechecks and `as_of` snapshots**:

```python
from memweave import MemWeaveClient
with MemWeaveClient.local("pearl-demo.sqlite3") as client:
    print(client.recall_context(client.default_scope, "pearlmarker")["context_markdown"])

    write = client.default_scope
    read = dict(write, session_id="build")
    decision = dict(memory_type="decision", slot_key="pearl_build",
                    code_anchors={"paths": ["src/build.py"]})
    first = client.ingest_agent_event(
        write, "pearlmarker uses Coral.", **decision, value="Coral",
        source_type="human_confirmed", external_event_id="pearl-coral",
    )
    corrected = client.ingest_agent_event(
        write, "pearlmarker uses Jade.", **decision, value="Jade", expected_version=1,
        source_type="assistant_checkpoint", external_event_id="pearl-jade",
    )
    assert corrected["memory"]["version"] == 2

    packet = client.recall_context(read, "pearlmarker", changed_paths=["src/build.py"])
    current = packet["context_markdown"]
    assert "Jade" in current and "Coral" not in current
    assert packet["needs_reverify"] and "path_changed:src/build.py" in packet["reasons"]
    source = client.get_source_turn(read, packet["citations"][0]["turn_id"])
    assert source["content"] == "pearlmarker uses Jade."
    print(current, source["source_type"], source["code_anchors"], sep="\n")

    past = client.recall_context(
        read, "pearlmarker", query_mode="as_of", as_of=first["memory"]["valid_from"]
    )
    history = past["context_markdown"]
    assert "Coral" in history and "Jade" not in history
    print(history)
```

> Exiting `with` cleanly closes the local database without opening an HTTP port. `source_type` records the caller-declared provenance—always verify critical decisions against their cited turns.

### 3. Review Project Decisions and Egress from the Terminal

Run two strictly read-only commands from your project root anytime to audit active decisions, stale code anchors and outbound data scopes:

```sh
memweave decisions --project . --verify
memweave doctor
```

- **Verification statuses**: `OK` (all available anchor checks passed) · `NEEDS_REVERIFY` (lists exact reasons such as `path_changed`, `file_missing` or `commit_moved`) · `UNKNOWN` (insufficient Git/hash evidence—never reported as `OK`). Filter with `--slot pearl_build` or add `--json` for scripts.
- **Pre-flight audit & 30-second smoke test**: `memweave doctor --json` inspects 15 setting sources, local caches and `data_egress`; from the MemWeave checkout, run `python -B scripts/smoke_local.py --summary` for a 30-second offline end-to-end check.

<details>
<summary><strong>Preview six-step output from <code>smoke_local.py --summary</code> (0 network, temporary DB)</strong></summary>

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

</details>

### 4. Explore MemWeave Studio in the Browser

Run `memweave` in a clean directory and open [MemWeave Studio](http://127.0.0.1:8000/) for a zero-config interactive demo (defaults to `fake` demo mode without touching project stores).

<details>
<summary><strong>Advanced: Share a standalone loopback HTTP server across processes</strong></summary>

Start a loopback-only local server in a clean directory:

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

Connect from other processes with `MemWeaveClient("http://127.0.0.1:8000")`. In `local` mode your application generates answers—chat and consolidation endpoints return `503 local_mode_unsupported`. See the [preset guide](docs/LOCAL_PRESETS.md) for supported modes.

</details>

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
| **Antigravity** | Plugin `v0.11.0` · Project stdio with `memweave init` and shared decision history | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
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

> The blind evaluations below are frozen `v0.9` results. Neither `v0.10.0` nor `v0.11.0` reran cloud question answering. Each experiment used the same reader and judge across arms. Historical settings differ from current presets. See the [v0.9 benchmark report](docs/BENCHMARKS_V09.md) for methods, statistical intervals and limitations.

### 1. LongMemEval-S · 50 Unseen Questions (100k-Token History)

| Base BM25 (Default) | Offline (¥0 Query LLM) | Full (E5 Dual Cognitive) | QueryOnly-4800 (¥0 Write) |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- `QueryOnly-4800` delivered all labeled turn-level evidence on **41/43** annotated questions (evidence coverage and answer accuracy are tracked separately; see [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md) for joint-run verdicts, citation counts and time-boundary audits).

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
| **Zero-Key Onboarding Timing** | `v0.10.0` measurement in an isolated clean checkout (pre-staged wheels, excluding first network download): venv + editable install + `memweave doctor` + 6-step smoke demo + live server SDK round-trip completed in **`19.934 s`** (≤ 180 s gate, 0 egress). |
| **Backend & Security Boundary** | `MEMWEAVE_MODE=local` and all 7 presets require **SQLite**; **PostgreSQL 16 + `pgvector`** runs in `fake` / `openai` server mode. Designed primarily for a trusted local machine with an isolated project DB—keep unauthenticated ports private, and bind identities to scopes with retention/erasure policies before shared multi-user deployment (see [SECURITY.md](SECURITY.md)). |
| **CI vs Local Suite Scope** | [GitHub Actions](.github/workflows/ci.yml) covers Python 3.11–3.13 for SQLite/Qdrant, license and version checks, and Docker PostgreSQL 16 with `pgvector`. In local `v0.11.0` M1 verification, the `local-embed` and Docker PG16 suites each passed `1,234/1,234` tests, including 61 explicit `postgres` cases. All `648/648` default BM25 outputs matched the baseline byte for byte. |

---

<div align="center">

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Apache-2.0 License](LICENSE)

</div>
