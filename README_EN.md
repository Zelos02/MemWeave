<div align="center">

# MemWeave

### A Reliable Local Hard Drive for AI: Never Drift on Code Decisions, Never Hallucinate Long Chats

**Share project decisions across IDEs · Flag stale code anchors (`NEEDS_REVERIFY`) · Trace every claim to `[turn:<uuid>]` · Read-only live-DB `memweave studio`**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-0.13.0-2055a0.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/memweave-ai.svg)](https://pypi.org/project/memweave-ai/)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[What It Fixes](#two-frustrations-one-engine) · [Track A: Coding Agents](#track-a--project-memory-for-coding-agents) · [Track B: Chat & Custom Agents](#track-b--long-conversation-memory-for-chatbots-and-agents) · [Modes & Privacy](#architecture-and-privacy-boundaries) · [Integrations](#supported-coding-agents-and-mcp-tools) · [Benchmarks & Real Cost](#historical-benchmarks-and-real-cost)

</div>

> **Tired of both of these?**
>
> 1. **While coding**: Yesterday you switched the build target from **`Coral`** to **`Jade`** in Antigravity. Today you open a fresh session—or jump into Codex—and the agent pulls back the obsolete plan or codes against an outdated assumption even though `src/build.py` already changed.
> 2. **In long conversations**: Fifty or a hundred turns into a chat with a personal assistant or custom agent, it either forgets earlier context or invents details from a blurry summary—and you have no way to verify where that claim came from.
>
> **MemWeave puts both tracks on one local-first authoritative store (single-file SQLite, plus PostgreSQL 16 + `pgvector` for shared deployments)**: versioned slot chains for active decisions, append-only verbatim turns for proof, **¥0** API fees and **zero outbound data** once your local model is cached.

| Which track are you here for? | What you get out of the box | Jump straight in |
| :--- | :--- | :--- |
| **Track A · Coding Agents**<br>Codex · Antigravity · Cursor · Claude Code | Shared project memory across IDEs; superseded decisions stay hidden; code edits trigger `NEEDS_REVERIFY` | **[Connect my coding agent ↓](#track-a--project-memory-for-coding-agents)** |
| **Track B · Chatbots & Custom Agents**<br>Long-horizon chat · Python SDK · Browser Studio | Append-only verbatim turns; offline entity dossiers & topic scenes; `[turn:<uuid>]` citations and `as_of` time travel | **[Connect my chat app or agent ↓](#track-b--long-conversation-memory-for-chatbots-and-agents)** |

![Coral to Jade decision correction, concurrency guard and as_of audit](docs/assets/workflow_correction_en.png)

---

## Two Frustrations, One Engine

Plain chat summaries and naive vector RAG look fine in 5-turn demos, then quietly break when plans change or conversations grow long. MemWeave replaces guesswork with verifiable database primitives:

| Everyday Failure | Without MemWeave (Summaries / Plain RAG) | With MemWeave (Verifiable Guarantees) |
| :--- | :--- | :--- |
| **You changed your mind, the AI didn't** | Semantic search resurfaces superseded choices and pollutes new sessions | Explicit slot version chains (`ADD / UPDATE / RETRACT`) + obsolete-source guard; `current` returns only active state and flags partial assertion conflicts by slot |
| **Code moved on, memory stayed stale** | Decisions drift after refactoring while the agent treats old notes as gospel | Decisions anchor to `commit_sha` and relative paths; file edits deterministically surface `NEEDS_REVERIFY` with zero server-side Git subprocesses |
| **Turn 80 hallucinations with no receipt** | Lossy summaries drop exact wording, speaker identity and timestamps | Append-only `turns` table separates `human_confirmed` vs `assistant_checkpoint`; every `[turn:<uuid>]` resolves verbatim and `as_of` replays any point in time |
| **Parallel overwrites & mystery cloud calls** | Concurrent agents clobber updates, or you never know what left your laptop | `expected_version` optimistic locks + transactional `external_event_id` idempotency; offline by default and `data_egress` disclosed before any cloud opt-in |

---

## Track A · Project Memory for Coding Agents

> **New here? Only read Options 0, 1, and 2**: no repo clone, no API keys, no background server terminal to manage. The wizard sets up offline **`local-hybrid`** (SQLite BM25 + local CPU E5—**¥0** API cost, **zero outbound data** once cached), or choose zero-model **`local-fast`** anytime.

### Option 0 · Easiest: Ask Your AI Assistant to Set It Up

Open your **target project** in Codex, Antigravity or Cursor and paste this prompt:

```text
Set up MemWeave for this project:
1. First ask which assistants I use (Codex / Antigravity / Cursor).
2. Check the distribution name memweave-ai. With Python 3.11+, prefer uv tool install "memweave-ai[local-embed]" or use pip install "memweave-ai[local-embed]" in an isolated virtual environment. Leave my project dependencies unchanged, do not read or write .env, and do not configure cloud keys. If the package is unavailable, ask before using a checkout.
3. Check E5 with memweave model status. Ask before downloading about 135 MB. Choose local-hybrid if verified and ready, otherwise use local-fast.
4. Back in my project, preview memweave init . with the selected --clients and --preset. Explain data_egress and the files to be changed. Wait for my approval before adding --apply. Stop on a conflicting registration.
5. In a clean temporary directory with the same local mode and preset, run memweave doctor --json and verify data_egress.offline_only is true. Explain how to reload the editor and try the three prompts. Keep machine-specific settings out of Git.
```

### Option 1 · Do It Yourself: Three Commands, Zero Clone

With **Python 3.11+** and `uv`, run these three commands in **your target project** (for air-gapped or source installs, expand the panel below):

```sh
uv tool install "memweave-ai[local-embed]"
memweave model download e5
memweave setup --project .
```

1. **Install the CLI**: The PyPI package is **`memweave-ai`** (the CLI command and Python import remain `memweave`). Using pip instead? Run `pip install "memweave-ai[local-embed]"` inside a dedicated virtual environment. If your shell cannot find `memweave`, run `uv tool update-shell` and reopen the terminal.
2. **Optionally prepare E5**: Line 2 asks before downloading about **135 MB** and verifies SHA-256 checksums. Skip it for pure keyword search (`--preset local-fast`).
3. **Preview, then apply**: Line 3 only previews changes. After checking `data_egress` and target files, run `memweave setup --project . --apply` to connect **Codex ↔ Antigravity** (add `--clients cursor` to both lines for **Cursor** alone). Reload your IDE and enable MemWeave.

> **Prefer a one-off `uvx` launch without installing?** Point your MCP client at `uvx --from memweave-ai memweave-mcp --project .` (BM25), or `uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid` once E5 is cached (requires `uvx` on your IDE's `PATH`).

<details>
<summary><strong>Expand: Offline installation or source checkout installer (PowerShell / Shell)</strong></summary>

From a **MemWeave checkout**, run one line for your OS:

**Windows PowerShell**

```powershell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

**macOS / Linux**

```sh
bash scripts/install.sh
```

The installer manages an isolated `.venv` in the checkout and installs `.[local-embed]` by default; add `-FastOnly` or `--fast-only` to skip vector extras and model download. When E5 is missing, it prompts before fetching from GitHub `models-v1` → Hugging Face with pinned SHA-256 verification, falling back to `local-fast` if declined or unavailable. For air-gapped installs, prepare `wheelhouse/` per [Contributing](CONTRIBUTING.md) and pass `-ModelDir` / `--model-dir`. In non-interactive runs, `-Yes` / `--yes` authorizes model download only; add `-Apply` / `--apply` separately to write registrations.

</details>

> [!TIP]
> Reload your editor and enable MemWeave (in Antigravity, import `.antigravity/mcp.json` via [Antigravity MCP settings](integrations/antigravity-plugin/README.md) if needed), then run the 3 prompts below to see it work live.

### Option 2 · Try These 3 Prompts Right Away (30-Second Proof)

Send these three prompts in order inside the same project (**note the timestamp from #1, and open a brand-new conversation for #3**—or switch to another connected IDE to verify cross-client sharing):

1. “Use MemWeave to remember that the demo project's build target is Coral. Tell me when that decision took effect.” *(Session 1 · write v1)*
2. “Correct that same build target to Jade and keep the old version.” *(Session 1 · update to v2)*
3. “Look up the current build target in MemWeave. Then use `as_of` at the first version's start time. What were the two values? Quote the original messages.” *(New Session 2 · verify)*

**What you will see**: **`Jade`** as the active target, **`Coral`** at the earlier timestamp, and verbatim source turns on both.

### Switch Presets, Audit Decisions, or Check Privacy Anytime

Run any of these from your target project root (activate your virtual environment first if installed with pip or from source; add `--clients cursor` for Cursor alone):

| Goal | Command |
| :--- | :--- |
| Open read-only live-DB Studio in your browser | `memweave studio` |
| Inspect active decisions & stale code anchors | `memweave decisions --project . --verify` |
| Read-only pre-flight audit of settings & egress | `memweave doctor` |
| Check local model cache & dependencies | `memweave model status` |
| Download offline E5 semantic model (~135 MB) | `memweave model download e5` |
| Switch to offline hybrid search (BM25 + E5) | `memweave setup --project . --preset local-hybrid --replace --apply` |
| Switch back to zero-model BM25 | `memweave setup --project . --preset local-fast --replace --apply` |
| Preview cloud-assisted query selection | `memweave init . --preset query-pro --replace --json` |
| Explicitly switch to cloud providers (`openai`) | `memweave setup --project . --mode openai --replace --apply` |
| Download larger BGE-M3 model (~585 MB) | `memweave model download bge` |

> **Verification statuses at a glance**: `OK` (anchor checks passed) · `NEEDS_REVERIFY` (exact reasons like `path_changed`, `file_missing`, `commit_moved`) · `UNKNOWN` (insufficient Git/hash evidence—never reported as `OK`).

<details>
<summary><strong>Expand: Launchers (<code>--launcher</code>), upgrades, manual 5-line JSON snippet &amp; safety rules</strong></summary>

- **Zero-server sharing**: Clients pointed at the same resolved project directory share one isolated SQLite store. `memweave-mcp --project .` reuses a verified local project daemon if active, or opens the WAL database directly. Windows users can also double-click [Start MemWeave.cmd](<Start MemWeave.cmd>) for Codex.
- **Choosing a launcher**: `--launcher auto` and `--launcher pinned` pin the current executable path; setup refuses to pin ephemeral `uvx` cache paths that can be evicted. Use `memweave setup --project . --launcher uvx --replace` to preview a portable `uvx` registration, then add `--apply` (self-check still runs offline via the local interpreter; your IDE needs `uvx` on `PATH`). If `memweave-mcp` is permanently on `PATH`, `--launcher portable` equals `--portable`.
- **Preview before replacing & zero keys on disk**: Omit `--apply` to inspect `data_egress` and target files first; conflicting registrations are refused by default, and `--replace` updates only the `memweave` entry while keeping other MCP servers untouched. Project MCP reads required env vars only from the launching process and **ignores the project's `.env`**. `local` vs `openai` and E5 (384-dim) vs BGE-M3 (1,024-dim) use separate databases—see the [preset guide](docs/LOCAL_PRESETS.md) and [third-party model notices](docs/THIRD_PARTY_MODEL_NOTICES.md).
- **Upgrading**: Run `uv tool upgrade memweave-ai`, or `pip install -U "memweave-ai[local-embed]"` in your virtual environment. When moving from an old source checkout, use a clean environment and preview/replace registrations if the executable path changes.
- **Manual registration & 5-line portable template**: `memweave init .` / `memweave init . --apply` without a preset keeps the default BM25 path. If your client starts in the project root with `memweave-mcp` on `PATH`, paste these 5 lines to run `memweave-mcp --project . --agent-id antigravity` (swap `antigravity` for `codex` or `cursor` on the other host):

```json
{
  "mcpServers": {
    "memweave": {"command": "memweave-mcp", "args": ["--project", ".", "--agent-id", "antigravity"]}
  }
}
```

</details>

---

## Track B · Long-Conversation Memory for Chatbots and Agents

Building a **conversational assistant, personal agent, or Python workflow**—or just want to test long-horizon memory visually before touching an IDE? Start directly on Track B:

### 1. Visual White-Box Console: Live-DB `memweave studio` & Zero-Config Demo

- **Inspect your real project or chat database (recommended, strictly read-only)**: Run `memweave studio` from your project root (or `memweave studio --db-path your.sqlite3`). It binds strictly to loopback `127.0.0.1:8765`, opens your browser automatically (`--no-browser`, `--no-verify`, `--port 0` supported), and replays committed WAL prefixes in memory—**zero write-lock contention with active IDEs, zero database mutations, strict same-origin/CSP anti-exfiltration headers**:
  - **Decisions & Code Staleness Board**: Live `NEEDS_REVERIFY`/`OK`/`UNKNOWN` badges, slot version chains (including `REJECTED_STALE` audits), verbatim turn drawer, and one-click verification prompt copy for your IDE;
  - **Long-Conversation `as_of` Replay & Knowledge**: Auto-discovered tasks/sessions, point-in-time `as_of` snapshots with zero future leakage, full-turn search, `entity_dossiers`, and `session_scenes`;
  - **Doctor & Redacted Export**: Built-in `data_egress` privacy audit + one-click redacted Markdown/JSON audit export, with ZH/EN toggle and optional 3-second auto-refresh.
- **Zero-config interactive sandbox**: Run `memweave` in any clean folder and open [MemWeave Studio](http://127.0.0.1:8000/) (starts in `fake` demo mode without touching real databases).

### 2. Embed Local Memory in 3 Lines of Python (No HTTP Port)

Install the SDK into the virtual environment that runs your script: `pip install "memweave-ai[local-embed]"` (note: `uv tool install` isolates the CLI and does not add the SDK to your project interpreter).

No separate FastAPI terminal needed—run the first 3 lines in an empty folder to query a local SQLite store, or run the full snippet below (verified verbatim offline in [test_readme_examples_contract.py](tests/test_readme_examples_contract.py)) to trace **Coral → Jade corrections, idempotent retries, `needs_reverify` on `src/build.py`, `get_source_turn` rechecks, and `as_of` snapshots**:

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

> Exiting `with` releases the SQLite connection cleanly with no open HTTP port. `source_type` records caller-declared provenance—verify critical facts against their cited turns anytime.

### 3. Shared HTTP Server, Streaming Chat & 30-Second Offline Verification

Need a multi-process loopback HTTP server, streaming `/chat` with offline Observer/Reflector consolidation (Entity Dossiers & MemScenes), or **PostgreSQL 16 + `pgvector`**? Expand below:

<details>
<summary><strong>Expand: Standalone HTTP server commands &amp; 30-second six-step offline check (<code>smoke_local.py --summary</code>)</strong></summary>

**Run a shared loopback HTTP server**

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

Connect from other processes with `MemWeaveClient("http://127.0.0.1:8000")`. In `local` mode your app generates answers—built-in chat and consolidation endpoints return `503 local_mode_unsupported`. For hosted chat and PostgreSQL 16 + `pgvector`, explicitly enable `openai` mode (see the [preset guide](docs/LOCAL_PRESETS.md)).

**30-second offline end-to-end verification (from a checkout: `python -B scripts/smoke_local.py --summary`, 0 network, temporary DB)**

```text
Step 1  pearl_build: Coral (v1) -> Jade (v2), expected_version=1
Step 2  REJECTED_STALE, 4 concurrent writers, race_winners=1, stale_rejections=4
Step 3  Stop and restart the service, cold_restart=true
Step 4  New session: Jade only, no Coral or cross-task data. Verbatim [turn:<uuid>] checks=2, source_errors=0
Step 5  Initial snapshot: Coral only, no Jade, as_of=true
Step 6  Offline isolation: external_requests=0, guard_violations=0, forbidden_constructors=0, lock_files=0, qdrant_files=0
```

</details>

---

## Architecture and Privacy Boundaries

MemWeave keeps **immutable turns, FTS5 lexical indexes, and optional `sqlite-vec` vectors** inside a single SQLite transaction so indexes never drift from truth. Every recall packet passes tenant/task isolation, obsolete-source filtering, hard `as_of` boundaries, and bounded token packing before delivery.

![MemWeave local-first bi-temporal auditable architecture](docs/assets/architecture_en.png)

### Three Modes & Seven Presets in One Glance

Choose a runtime mode first, then pick a `local` preset if needed (inspect `data_egress` anytime with `memweave doctor --json`):

| Mode | Where you use it | Data egress & cost |
| --- | --- | --- |
| `local` | IDE project MCP or embedded SQLite | Empty & offline presets are **0 egress, ¥0 API fees**; explicit query/cognitive presets send only authorized snippets to your configured provider |
| `fake` | Run `memweave` in a clean folder for Studio | Zero-config simulated demo isolated from real project stores |
| `openai` | Explicitly configured OpenAI-compatible provider | Chat, embeddings, and consolidation call your configured service (supports PG16 + `pgvector`; does not combine with local presets) |

| What you need | `MEMWEAVE_LOCAL_PRESET` | Local model size | Privacy & cost in one line |
| :--- | :--- | :---: | :--- |
| **Exact lookup for paths, commands, ticket IDs** | Empty or `local-fast` | `0 MB` | **100% offline** (SQLite FTS5 BM25, ¥0) |
| **Match rephrased history & engineering context** | `local-hybrid` | `~135 MB` (E5) | **100% offline once cached** (lexical + CPU vector fusion, ¥0) |
| **Multi-session synthesis or offline dossiers** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **Explicit opt-in**: sends only queries, candidate snippets, or authorized consolidation windows (`cognitive-offline` retrieves offline) |

![Preset data-egress privacy matrix and unified three-surface contract](docs/assets/presets_egress_en.png)

---

## Supported Coding Agents and MCP Tools

Attach MemWeave to the editor you already love via standard MCP (`POST /mcp` and `memweave-mcp` stdio share **11 tools**) or project hooks:

| Client / Surface | Integration | Guide |
| :--- | :--- | :--- |
| **Codex** | Windows launcher ([Start MemWeave.cmd](<Start MemWeave.cmd>)) + isolated project DB + resilient Stop hook + MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | Native MCP (HTTP / stdio) + project memory instructions | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | MCP configuration + cross-session recall workflow | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | Plugin `v0.13.0` · Project stdio with `memweave init` and shared decision history | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
| **WPS Comate** | MCP tool integration guide | [integrations/wps-comate/README.md](integrations/wps-comate/README.md) |

The server also serves [MemWeave Studio](http://127.0.0.1:8000/) and [OpenAPI docs](http://127.0.0.1:8000/docs), supporting MCP protocol dates `2026-07-28`, `2025-11-25`, `2025-06-18`, `2025-03-26`, and `2024-11-05`.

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

> No cherry-picking, no hidden bills. The deterministic coding-agent benchmarks (**Ext-2a / Ext-2b**) are 100% reproducible offline at ¥0; the long-conversation cloud QA evaluations below are frozen **`v0.9` results** (`v0.10.0` through `v0.13.0` focused on local hardening, offline retrieval, visual auditing, and packaging without rerunning cloud QA).

### 1. Coding-Agent Decision & Anti-Contamination Benchmark (Ext-2a / Ext-2b · ¥0 Offline Reproducible)

Across 5 isolated multi-commit real Git sandbox repositories (`Ext-2a` frozen test split, 64 questions under an identical `1,800`-token budget and shared offline E5 weights), MemWeave was tested head-to-head against Rolling-Window, Plain-BM25, Plain-Vector-RAG, and **Recency-Weighted Vector RAG**:

| Key Metric (Ext-2a `v0.12.0` Blind Baseline) | Window / BM25 / Vector / Recency-Vector | MemWeave (Fast / Hybrid) |
| :--- | :--- | :--- |
| **Obsolete Constraint Contamination ↓** | BM25 / Vector / **Recency-Vector all `9/9` (100% polluted)** | **`0/9` (0% polluted)** with `9/9` active hits |
| **`as_of` Point-in-Time & Future Leakage ↓** | All 4 baselines **`5/5` (100% future leakage)**, `0/5` exact | **`5/5` exact restore, `0/5` future leakage** |
| **Real Git Code Anchor Staleness (`NEEDS_REVERIFY`)** | Unsupported | **`15/15` detections & exact reasons · `0/5` sibling FP · `0/10` false OK** |
| **Optimistic Locks · Idempotency · Citations** | Unsupported | **`5/5` stale writes blocked · `5/5` idempotent · `194/194` verbatim turns** |

![Six baselines under the same token budget across retrieval, code anchors, and latency](docs/assets/coding_ext2_en.png)

- **Honest gap & `v0.12.1` tail-backfill update**: `Ext-2a` also exposed a real `v0.12.0` weakness—on unslotted free-text prose, Plain-Vector-RAG scored `5/5` while `v0.12.0` `local-hybrid` scored `1/5` due to strict cutoff thresholds and idle budget. In `v0.12.1`, `local-hybrid` adds **monotonic empty-context rescue + append-only unused-budget semantic backfill** (strictly isolated from all other presets): on consumed **LoCoMo P0 offline replay**, full question coverage rose from `33/93 (35.48%)` to **`36/93 (38.71%)` (`+3` questions / `+4` sources)** with **0 regression on LongMemEval-S (`69` questions)** and `194/194` byte-identical assembly on `query-pro` and `cognitive-offline`. On non-blind `Ext-2a test` reference, unslotted prose rose to `5/5` and paraphrase to `3/5` (a new `Ext-2b` split hit a lexical ceiling where even Plain-BM25 scored `10/10`, confirming 0 regression and 0 contamination). See [Ext-2a report](docs/BENCHMARKS_CODING_EXT2.md) and [Ext-2b report](docs/BENCHMARKS_CODING_EXT2B.md).

### 2. LongMemEval-S · 50 Unseen Questions (`v0.9` · 100k-Token Conversations)

| Base BM25 (Default) | Offline (¥0 Query LLM) | Full (E5 Dual Cognitive) | QueryOnly-4800 (¥0 Write) |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- `QueryOnly-4800` retrieved all labeled turn-level evidence on **41/43** annotated questions (evidence coverage and answer accuracy are tracked separately; full joint verdicts, citation audits, and time-boundary checks live in [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)).

### 3. LoCoMo `conv-50` · 100 New Questions: 79% Fewer Tokens, Yet Sometimes a Higher Bill?

| Strict Metric | T0 Full Text (23.6k tok) | T1 Early Query | T4 Full-E5 | T5 BGE (¥0 Write) |
| :--- | :---: | :---: | :---: | :---: |
| **Strict Correct / 100** | `79` | `68` | `72` | **`74`** |
| **Reader Input vs Full Text** | Baseline | `−94.86%` | `−78.53%` | **`−78.98%`** |

- Paired difference for `T5` vs `T0`: **`−5 [−13, +3] pp`** (95% CI; one conversation does not prove universal equivalence).
- **The honest cost lesson: prefix caching flips the bill**. On Bailian, **98.87%** of full-text reader input hit prefix cache, leaving `T0` at an estimated **`¥0.233`** per 100 questions vs **`¥0.885`** for `T5` (**`3.80×`**—because the `Listwise Selector` accounted for **94.2%** of retrieval LLM spend with 0 cache hits). Flip the workload to low cache reuse or shifting prefixes (all inputs uncached), and `T5`'s upper bound (**`¥1.398`**) drops well below `T0`'s input-only floor (**`¥2.358`**). **Cutting reader tokens does not automatically cut your bill**—which is why MemWeave defaults to ¥0 offline retrieval first.

![Separate accuracy results, joint verdict and cost reversal with cache reuse](docs/assets/benchmarks_en.png)

---

## Local Performance and Deployment Boundaries

![Local SQLite engine benchmarks, 19.9 s zero-key onboarding breakdown and backend boundaries](docs/assets/performance_en.png)

| Area | Measured Numbers & Honest Boundaries |
| :--- | :--- |
| **Single-Host Warm Latency** | CPU E5 hybrid + offline cognitive retrieval on 10k turns: Auto **`52.2 ms`**, MCP **`84.6 ms`** P95 (10 warm-ups, 80 runs). A separate synthetic SQLite benchmark (3,600 active slots, 2,100 historical versions) hit **`43.8 ms`** P95 for prior-slot selection (8 warm-ups, 60 runs). Single-host figures only—**not a concurrent QPS SLA**. |
| **Zero-Key Onboarding Timing** | `v0.10.0` measurement in an isolated clean checkout (pre-staged wheels, excluding first network download): venv + editable install + `memweave doctor` + 6-step smoke demo + live SDK round-trip took **`19.934 s`** (well under the 180 s gate, 0 egress). |
| **Backend & Security Boundary** | `MEMWEAVE_MODE=local` and all 7 presets require **SQLite**; **PostgreSQL 16 + `pgvector`** runs in `fake` / `openai` server mode. Built first for a trusted local machine with an isolated project DB—keep unauthenticated ports private, and bind identities to scopes with retention/erasure policies before shared multi-user deployment (see [SECURITY.md](SECURITY.md)). |
| **CI vs Local Suite Scope** | [GitHub Actions](.github/workflows/ci.yml) covers Python 3.11–3.13 for SQLite/Qdrant, license/version checks, and Docker PostgreSQL 16 + `pgvector`. In local `v0.11.0` M1 verification, the `local-embed` and Docker PG16 suites each passed `1,234/1,234` tests (61 explicit `postgres` cases), and all `648/648` default BM25 outputs matched byte for byte. |

---

<div align="center">

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Apache-2.0 License](LICENSE)

</div>
