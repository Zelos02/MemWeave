<div align="center">

# MemWeave

### Local-First Decision History & Verbatim Provenance for Coding Agents

**Share project decisions across clients · Flag stale code anchors (`NEEDS_REVERIFY`) · Revisit history via `as_of` & `[turn:<uuid>]`**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.12.0-2055a0.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/memweave-ai.svg)](https://pypi.org/project/memweave-ai/)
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
| **Silent overwrites and unclear privacy** | Parallel agents overwrite newer choices or send code to a provider unexpectedly | `expected_version` locks and transactional `external_event_id` idempotency protect updates. The wizard recommends offline retrieval and the preview lists possible transfers in `data_egress`. |

---

## Three Minutes, Zero API Keys

> **First-time users only need Options 0, 1, and 2**: your IDE starts project memory in **`local`** mode, and the guided installer recommends **`local-hybrid`** (SQLite BM25 + local CPU E5 semantic search—**¥0** API fees and **zero outbound project data** once cached). Want a zero-model exact-lookup install for paths, commands, and ticket IDs? Choose **`local-fast`**. You can switch anytime under [Switch Project Modes and Presets](#switch-project-modes-and-presets).
>
> Install via **Option 0** or **Option 1**, then test immediately with **Option 2**.

### Option 0 · Zero-Effort Setup: Ask Your AI Assistant to Install MemWeave

Open your **target project** in Codex, Antigravity or Cursor, click the **Copy** button in the top-right corner below, and paste this message to your assistant:

```text
Set up MemWeave for this project:
1. First ask which assistants I use (Codex / Antigravity / Cursor).
2. Check the distribution name memweave-ai. With Python 3.11+, prefer uv tool install "memweave-ai[local-embed]" or use pip install "memweave-ai[local-embed]" in an isolated virtual environment. Leave my project dependencies unchanged, do not read or write .env, and do not configure cloud keys. If the package is unavailable, ask before using a checkout.
3. Check E5 with memweave model status. Ask before downloading about 135 MB. Choose local-hybrid if verified and ready, otherwise use local-fast.
4. Back in my project, preview memweave init . with the selected --clients and --preset. Explain data_egress and the files to be changed. Wait for my approval before adding --apply. Stop on a conflicting registration.
5. In a clean temporary directory with the same local mode and preset, run memweave doctor --json and verify data_egress.offline_only is true. Explain how to reload the editor and try the three prompts. Keep machine-specific settings out of Git.
```

### Option 1 · Connect a project in three commands without cloning

Use Python 3.11+ and uv. Run these commands in **the project you want to connect** once `memweave-ai` is available on PyPI. Before publication or for offline use, follow the source instructions below.

```sh
uv tool install "memweave-ai[local-embed]"
memweave model download e5
memweave setup --project .
```

1. **Install the tool.** uv isolates the CLI from your project. If the command is missing, run `uv tool update-shell` and reopen your terminal. With pip, replace the first line with `pip install "memweave-ai[local-embed]"` in a dedicated virtual environment. Check the distribution name carefully. Install `memweave-ai` and use `memweave` for the command and Python import.
2. **Choose whether to download E5.** The second command asks before downloading about 135 MB in a terminal and verifies SHA-256. You can skip it. Setup recommends `local-hybrid` when the model and dependencies are ready and uses `local-fast` otherwise. Add `--preset local-fast` for BM25 even if E5 is cached.
3. **Review the preview.** The third command only previews changes. Check `data_egress` and the target files, then run `memweave setup --project . --apply` to connect Codex ↔ Antigravity. For Cursor alone, add `--clients cursor` to both commands. Reload your IDE and enable MemWeave.

**One-off MCP sessions.** Have your client launch `uvx --from memweave-ai memweave-mcp --project .` from the project for BM25. With E5 cached, use `uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid`. The first launch may download packages.

<details>
<summary>Offline installation or source development (PowerShell / Shell)</summary>

Make sure **Python 3.11+** is installed, open a terminal in the **MemWeave checkout**, and run one line for your OS:

**Windows PowerShell**

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

**macOS / Linux**

```sh
bash scripts/install.sh
```

The script creates or reuses an isolated `.venv` and installs `.[local-embed]` by default. Keep the checkout and environment in place. For offline installation, prepare `wheelhouse/` as described in [Contributing](CONTRIBUTING.md) and point `-ModelDir` or `--model-dir` at a local model folder.

1. **Prepare the model.** A verified cache is reused. If E5 is missing, the installer prompts in a terminal before downloading about 135 MB. It tries GitHub `models-v1` first, then Hugging Face, and checks each file against its pinned SHA-256. If you decline, the download fails or optional dependencies are missing, it falls back to `local-fast`. Add `-FastOnly` or `--fast-only` to skip both the extra and the model.
2. **Connect the project.** In `memweave setup` enter your project directory. Choose `1` for Codex ↔ Antigravity, `4` for Cursor or `5` for all three. If prompted for a preset, press Enter to accept the recommendation.
3. **Review and confirm.** Check the project, preset and files, then enter `y`. Offline presets run diagnostics and a real MCP handshake in a temporary directory. The generated files pin the executable, so the IDE needs no `PATH` changes or separate server terminal.

Non-interactive installs preview by default. The installer's `-Yes` / `--yes` authorizes the model download only. Add `-Apply` / `--apply` separately to write registrations.

</details>

> [!TIP]
> Reload your editor and enable MemWeave (if using Antigravity, import `.antigravity/mcp.json` into [Antigravity MCP settings](integrations/antigravity-plugin/README.md) as needed). Then run the 3 prompts below to verify your editor is connected to your project store.

### Option 2 · Try These 3 Prompts Right Away

Send these three prompts in order inside the same project (**note the timestamp returned by #1, and start a brand-new conversation for #3**—or switch to another connected assistant to test cross-client sharing):

1. “Use MemWeave to remember that the demo project's build target is Coral. Tell me when that decision took effect.” *(Session 1 · write v1)*
2. “Correct that same build target to Jade and keep the old version.” *(Session 1 · update to v2)*
3. “Look up the current build target in MemWeave. Then use `as_of` at the first version's start time. What were the two values? Quote the original messages.” *(New Session 2 · verify)*

**Expected result**: **`Jade`** as the current target and **`Coral`** at the first timestamp, both citing the original turns. If the assistant cannot see MemWeave tools, verify that it opened the same project folder and that MemWeave is enabled in MCP settings.

---

### Switch Project Modes and Presets

Run these commands in the target project. For pip or source installations, activate the environment containing MemWeave first. By default setup updates Codex and Antigravity. Add `--clients cursor` for Cursor alone.

| Goal | Command |
| --- | --- |
| Inspect dependencies and cached files | `memweave model status` |
| Prepare E5, about 135 MB | `memweave model download e5` |
| Switch to offline semantic search | `memweave setup --project . --preset local-hybrid --replace --apply` |
| Switch back to BM25 | `memweave setup --project . --preset local-fast --replace --apply` |
| Preview cloud-assisted selection | `memweave init . --preset query-pro --replace --json` |
| Explicitly switch to cloud providers | `memweave setup --project . --mode openai --replace --apply` |
| Prepare BGE-M3, about 585 MB | `memweave model download bge` |

- **Preview before replacing**: omit `--apply` to inspect `data_egress` and target files first. Conflicting entries are refused by default; `--replace` replaces only the selected clients' `memweave` entry (including its custom args/env) while keeping unrelated MCP servers intact. Reload your IDE after applying, and stop any incompatible project daemon first. Upgrading from a `--fast-only` install? Run `python -m pip install -e ".[local-embed]"` in the same checkout `.venv` first.
- **Zero keys on disk**: project MCP reads only the required variables from the launching process and **ignores the project's `.env`**. Query and cognitive presets require `CHAT_*`; `openai` mode also requires `EMBEDDING_*` and `CONSOLIDATION_*`. Supply keys through the process environment—never write them into registration files (cloud self-checks validate local settings only).
- **Separate databases**: switching between `local` and `openai` selects separate databases without migrating history; E5 (384-dim) and BGE-M3 (1,024-dim) require separate vector databases. See the [preset guide](docs/LOCAL_PRESETS.md) and [model sources and checksums](docs/THIRD_PARTY_MODEL_NOTICES.md).

**Choose a launcher.** Both `--launcher auto` and `--launcher pinned` pin the current executable. uvx can evict temporary environments, so setup refuses to pin those paths. Preview a switch with `memweave setup --project . --launcher uvx --replace` and add `--apply` after review. The IDE needs uvx on PATH. Setup uses the current Python for its temporary handshake. uvx may fetch dependencies when the IDE starts it. For a persistent command on PATH, `--launcher portable` is equivalent to `--portable`.

**Upgrade with your installer.** Run `uv tool upgrade memweave-ai` or use `pip install -U "memweave-ai[local-embed]"` in the original virtual environment. When moving from a legacy checkout, start in a separate environment to avoid conflicting entry points. Preview and replace registrations if the executable path changes.

### Advanced · Manual CLI Registration & Portable Config

For a first manual registration, preview with the first line and apply with the second. Without a preset, `memweave init` and `memweave-mcp --project .` retain the original BM25 path even if a model is cached.

```sh
memweave init .
memweave init . --apply
```

- **Targeting & automation**: Add `--clients cursor` for Cursor alone; for scripts or agent automation, preview with `memweave setup --project . --clients codex,antigravity,cursor --json`, then pass `--apply` or `--yes` (non-interactive runs default to preview, keep unrelated MCP servers intact, and reject conflicting registrations; keep machine-specific files out of Git via `.git/info/exclude`).
- **Portable command & 5-line snippet**: Pass `--portable` if your IDE can already find a global `memweave-mcp` on `PATH`; if your client also starts in the project root, paste these 5 lines to run `memweave-mcp --project . --agent-id antigravity` over stdio (swap `antigravity` for `codex` or `cursor` on the other host):

```json
{
  "mcpServers": {
    "memweave": {"command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]}
  }
}
```

> [!NOTE]
> **How zero-server sharing works**: Pointing both clients at the same resolved project directory shares one isolated SQLite store. `memweave-mcp --project .` reuses a verified local project daemon if running, or opens the SQLite WAL database directly—no separate terminal required. On Windows, you can also double-click [Start MemWeave.cmd](<Start MemWeave.cmd>) for the Codex launcher.

### Advanced · Embed Local Memory in Three Lines (No HTTP Port)

Install the SDK with `pip install "memweave-ai[local-embed]"` in the Python environment that runs your script. A uv tool installation keeps the CLI in its own environment.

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

### Advanced · Review Project Decisions and Egress from the Terminal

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

### Advanced · Explore MemWeave Studio in the Browser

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

### Three Runtime Modes and Seven Local Presets

MemWeave offers three runtime modes—**`local`**, **`fake`**, and **`openai`**—with seven optional presets scoped exclusively to `local` + SQLite:

| Mode | Entry point | Data and cost |
| --- | --- | --- |
| `local` | Project MCP in your IDE (default SQLite engine) | Empty and offline presets incur no model API charges; explicit query or cognitive presets can send data to a provider |
| `fake` | Run `memweave` without configuration in a clean directory for Studio | Simulated providers and a zero-config demo store separate from your IDE project |
| `openai` | Explicitly selected OpenAI-compatible providers | Chat, embeddings and consolidation send data to configured services and incur fees; cannot be combined with local presets |

All seven presets require `local` mode and SQLite: pass `--preset` for project stdio or `MEMWEAVE_LOCAL_PRESET` for a standalone HTTP server. Clients inherit server limits when budgets are omitted.

| What You Need | `MEMWEAVE_LOCAL_PRESET` | Local Model Size | Data Egress & Cost |
| :--- | :--- | :---: | :--- |
| **Exact lookup for paths, commands, ticket IDs** | Empty or `local-fast` | `0 MB` | **100% offline** (SQLite FTS5 BM25, ¥0 model cost) |
| **Match rephrased engineering descriptions** | `local-hybrid` | `~135 MB` (E5) | **100% offline once cached** (calibrated lexical + CPU vector fusion) |
| **Synthesize clues across long multi-session threads** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **Explicit opt-in**: planner sends queries, selection sends candidate excerpts, consolidation sends authorized windows & prior facts |

> [!TIP]
> Query presets can send the question and authorized candidate excerpts. Cognitive consolidation may send turn windows and prior facts. In `cognitive-offline`, only retrieval is offline. Preview project registrations as shown above. Use `memweave doctor --json` for the standalone server's own settings.

![Preset data-egress privacy matrix and unified three-surface contract](docs/assets/presets_egress_en.png)

---

## Connect Your Coding Agents

Attach MemWeave to your existing agent via MCP or project hooks without switching editors or runtimes:

| Client / Surface | Integration | Guide |
| :--- | :--- | :--- |
| **Codex** | Windows launcher ([Start MemWeave.cmd](<Start MemWeave.cmd>)) + isolated project DB + resilient Stop hook + MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | Native MCP (HTTP / stdio) + project memory instructions | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | MCP configuration + cross-session recall workflow | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | Plugin `v0.12.0` · Project stdio with `memweave init` and shared decision history | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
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

> The blind evaluations below are frozen `v0.9` results. Versions `v0.10.0` through `v0.12.0` did not rerun cloud question answering. Each experiment used the same reader and judge across arms. Historical settings differ from current presets. See the [v0.9 benchmark report](docs/BENCHMARKS_V09.md) for methods, statistical intervals and limitations.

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
