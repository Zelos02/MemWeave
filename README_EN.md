<div align="center">

# MemWeave

### A Reliable Local Hard Drive for AI: Never Drift on Code Decisions, Never Hallucinate Long Chats

**Share project decisions across IDEs · Flag stale code anchors (`NEEDS_REVERIFY`) · Trace every claim to `[turn:<uuid>]` · Read-only live-DB `memweave studio`**

[简体中文](README.md) · **English**

[![Version](https://img.shields.io/badge/version-1.0.1-2055a0.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/memweave-ai.svg)](https://pypi.org/project/memweave-ai/)
[![License](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

[Two Everyday Failures](#you-have-hit-both-of-these-moments) · [Track A: Coding Agents](#track-a--project-memory-for-coding-agents) · [Track B: Chat & Custom Agents](#track-b--long-conversation-memory-for-chatbots-and-agents) · [Modes & Privacy](#architecture-and-privacy-boundaries) · [Benchmarks & Real Cost](#historical-benchmarks-and-real-cost) · [v1.0 API Stability](docs/API_STABILITY.md) · [Upgrading](docs/UPGRADING.md)

</div>

---

## You Have Hit Both of These Moments

> **Moment 1 · Changed the plan Tuesday, ambushed by the old plan Wednesday**
> Yesterday in Antigravity you switched the build target from **`Coral`** to **`Jade`** and edited `src/build.py`. Today you open a fresh session in Codex, and naive vector search pulls back the superseded **`Coral`** plan as if it were still active—so the agent codes against obsolete rules until things break.
>
> **Moment 2 · Turn 80 hallucinations with zero receipt**
> Weeks into a long chat with a personal assistant or custom agent backed by rolling summaries, it confidently cites a constraint you supposedly agreed to—yet you cannot inspect who actually said it, or rewind to what was true last Tuesday.

**MemWeave turns fuzzy chat summaries into an auditable local ledger** (single-file SQLite, plus PostgreSQL 16 + `pgvector` for shared servers): versioned chains for active decisions, append-only verbatim turns for proof, automatic `NEEDS_REVERIFY` alerts when anchored files change—offline out of the box (**¥0 API cost, zero outbound data**).

| Which track are you here for? | One line to start | What you get immediately |
| :--- | :--- | :--- |
| **Track A · Coding Agents**<br>Codex · Antigravity · Cursor · Claude Code · VS Code · OpenCode · Gemini CLI · WorkBuddy | `uv tool install "memweave-ai[local-embed]"` | **[Connect my coding agent ↓](#track-a--project-memory-for-coding-agents)**<br>Shared IDE decisions · Git ADR sync · Auto loop & drift alerts |
| **Track B · Chatbots & Custom Agents**<br>Long-horizon chat · Python SDK · [4 Offline Examples](examples/README.md) · Studio | `pip install "memweave-ai[local-embed]"` | **[Connect my chat app or agent ↓](#track-b--long-conversation-memory-for-chatbots-and-agents)**<br>3-line local SQLite · Verbatim proof · `as_of` time travel |

![Coral to Jade decision correction, concurrency guard and as_of audit](docs/assets/workflow_correction_en.png)

<details>
<summary><strong>📸 Expand live <code>memweave studio</code> single- &amp; multi-repo screenshots (read-only by default · multi-repo overview &amp; search · EN / 中文)</strong></summary>

> Run `memweave studio` from any connected project for a single-repo workbench, or run `memweave studio --all` / `--projects DIR1 DIR2` for a strictly read-only **multi-repo workspace** on loopback `127.0.0.1`—zero CDN, zero write locks alongside active Codex / Antigravity / Cursor sessions. For governed single-repo edits, explicitly pass `--project . --allow-write`.

**1. Multi-Repo Workspace Overview & Fault-Isolated Board (`v0.15.0` · `memweave studio --all`)**: Inspect active decisions, `To reverify` code staleness, `.memweave/decisions.lock.json` sync drift, and isolated missing-DB states across all local projects in one console—with a top-bar switcher and cross-repo search while keeping every project's memory strictly isolated.

![Multi-repo workspace overview and fault-isolated board](docs/assets/studio_workspace_en.png)

**2. Decisions, Code Staleness & Git Team Ledger Board**: Live `Recheck` (`path_changed:src/build.py`), `Verified`, and `Unknown` badges plus a collapsible read-only `.memweave/decisions.lock.json` team diff bar and one-click verification actions.

![Decisions and code staleness board](docs/assets/studio_decisions_en.png)

**3. Slot Version Lineage, Controlled Governance & Stale-Write Audit Drawer**: Inspect `v1 (Coral) → v2 (Jade)` transitions, blocked `REJECTED_STALE` concurrent writes, and governed update/retract actions with clickable turn citations.

![Version lineage and stale-write audit drawer](docs/assets/studio_versions_en.png)

**4. Privacy Diagnostics, Cross-Session Search & Redacted Export**: Inspect `data_egress` transparency, search across sessions, and download allowlist-redacted Markdown or JSON audit reports in one click.

![Privacy diagnostics and redacted audit export](docs/assets/studio_privacy_en.png)

</details>

---

### Without vs. With MemWeave

| Everyday Failure | Plain Summaries / Naive RAG | MemWeave (Database-Level Guarantees) |
| :--- | :--- | :--- |
| **You changed your mind, the AI didn't** | Semantic search resurfaces superseded choices and pollutes new sessions | Explicit slot version chains (`ADD / UPDATE / RETRACT`) + obsolete-source guard; `current` returns active state only |
| **Code moved on, memory stayed stale** | Decisions drift after refactoring while the agent treats old notes as truth | Decisions anchor to `commit_sha` and relative paths; file edits deterministically surface `NEEDS_REVERIFY` (0 server Git subprocesses) |
| **Turn 80 hallucinations with no receipt** | Lossy summaries drop exact wording, speaker identity and timestamps | Append-only `turns` table separates `human_confirmed` vs `assistant_checkpoint`; `[turn:<uuid>]` resolves verbatim and `as_of` replays history |
| **Parallel overwrites & mystery cloud calls** | Concurrent agents clobber updates, or data quietly leaves your laptop | `expected_version` optimistic locks + `external_event_id` idempotency; offline by default with explicit `data_egress` previews |

---

## Track A · Project Memory for Coding Agents

> **First time? Only read Options 0, 1, and 2**: no repo clone, no API keys, no background server terminal. The wizard configures offline **`local-hybrid`** (BM25 + local CPU E5—**¥0** API fees, **zero outbound data** once cached), or switch to zero-model `local-fast` anytime.

### Option 0 · Easiest: Ask Your AI Assistant to Install It

Open your **target project** in Codex, Antigravity or Cursor and paste this message:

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

1. **Install the CLI**: The PyPI distribution is **`memweave-ai`** (the CLI command and Python import remain `memweave`). Prefer pip? Run `pip install "memweave-ai[local-embed]"` in a dedicated virtual environment. If `memweave` isn't found yet, run `uv tool update-shell` and reopen your terminal.
2. **Optional E5 model**: Line 2 prompts before downloading about **135 MB** with SHA-256 verification. Skip it for zero-model keyword search (`--preset local-fast`).
3. **Preview, then apply**: Line 3 only previews changes. Review `data_egress`, then run `memweave setup --project . --apply` for **Codex ↔ Antigravity** (for **Cursor**, **Claude Code**, **WorkBuddy**, or **DeepSeek Harness**, pass `--clients cursor`, `claude-code`, `workbuddy`, or `deepseek-harness`; add `--with-automation` to also generate standalone rules and zero-port `SessionStart`/`Stop` hooks). Reload your IDE and enable MemWeave.

> **Prefer a one-off `uvx` launch without installing?** Point your MCP client at `uvx --from memweave-ai memweave-mcp --project .` (BM25), or `uvx --from "memweave-ai[local-embed]" memweave-mcp --project . --preset local-hybrid` once E5 is cached (requires `uvx` on your IDE's `PATH`).

<details>
<summary><strong>Expand: Air-gapped / source checkout installer (PowerShell / Shell)</strong></summary>

From a **MemWeave checkout**, run one line for your OS:

```powershell
# Windows PowerShell
powershell -ExecutionPolicy Bypass -File scripts/install.ps1
```

```sh
# macOS / Linux
bash scripts/install.sh
```

The script creates an isolated `.venv` in the checkout and installs `.[local-embed]` by default; pass `-FastOnly` or `--fast-only` to skip vector extras and model downloads. When E5 is missing, it prompts before fetching GitHub `models-v1` → Hugging Face with pinned SHA-256 verification, falling back to `local-fast` if declined or unavailable. For offline machines, prepare `wheelhouse/` per [Contributing](CONTRIBUTING.md) with `-ModelDir` / `--model-dir`. In non-interactive runs, `-Yes` / `--yes` authorizes model download only; add `-Apply` / `--apply` separately to write registrations.

</details>

> [!TIP]
> Reload your editor and enable MemWeave (in Antigravity, import `.antigravity/mcp.json` via [Antigravity MCP settings](integrations/antigravity-plugin/README.md) if needed), then test with the 3 prompts below.

### Option 2 · Try These 3 Prompts Right Away (30-Second Proof)

Send these three prompts in order inside the same project (**note the timestamp from #1, and open a brand-new conversation for #3**—or switch to another connected IDE to verify cross-client sharing):

1. “Use MemWeave to remember that the demo project's build target is Coral. Tell me when that decision took effect.” *(Session 1 · write v1)*
2. “Correct that same build target to Jade and keep the old version.” *(Session 1 · update to v2)*
3. “Look up the current build target in MemWeave. Then use `as_of` at the first version's start time. What were the two values? Quote the original messages.” *(New Session 2 · verify)*

**What you will see**: **`Jade`** as the active target, **`Coral`** at the earlier timestamp, and verbatim source turns on both. Run `memweave studio` right afterward to inspect those exact versions visually in your browser!

### Everyday Commands Cheat Sheet

| Goal | Command |
| :--- | :--- |
| Open read-only live-DB Studio (decisions, global search, Git diff & export) | `memweave studio` |
| Unlock controlled browser decision governance (requires `--project`) | `memweave studio --project . --allow-write` |
| Audit active decisions & code anchors (`OK` / `NEEDS_REVERIFY` / `UNKNOWN`) | `memweave decisions --project . --verify` |
| Check stale decisions / print non-destructive Git hook snippet | `memweave hook git-status --stale-only` / `--snippet` |
| Preview MCP + standalone rules + lifecycle hooks together | `memweave init . --clients claude-code,cursor,workbuddy --with-automation` |
| Print DeepSeek Harness (`dsh`) YAML patch (snippet-only, never edits `$DSH_HOME`) | `memweave init . --clients deepseek-harness` |
| Cold-start knowledge importer: offline preview/import of ADRs, `CLAUDE.md`/`AGENTS.md` or JSONL (read-only by default, zero-echo guards) | `memweave import docs/adr CLAUDE.md` (add `--apply` to write) |
| Team living ADR: preview/export `human_confirmed` decisions to Git (private turns stay local) | `memweave sync export --markdown` (add `--apply` to write) |
| Team living ADR: diff or idempotently import Git decisions (conflict-safe by default) | `memweave sync diff` / `memweave sync import --apply` |
| PR / CI zero-DB decision staleness gate (3-source diff, Markdown / SARIF 2.1.0 & official Action) | `memweave sync check --base origin/main --format markdown` (or `--format sarif`) |
| Read-only pre-flight audit of settings, caches & egress | `memweave doctor` |
| Check local model cache & dependencies | `memweave model status` |
| Download offline E5 (~135 MB) or BGE-M3 (~585 MB) | `memweave model download e5` / `memweave model download bge` |
| Switch to offline hybrid search (BM25 + E5) | `memweave setup --project . --preset local-hybrid --replace --apply` |
| Switch back to zero-model BM25 | `memweave setup --project . --preset local-fast --replace --apply` |
| Preview cloud-assisted query selection | `memweave init . --preset query-pro --replace --json` |
| Explicitly switch to cloud providers (`openai`) | `memweave setup --project . --mode openai --replace --apply` |

<details>
<summary><strong>Expand: Launchers (<code>--launcher</code>), upgrades, manual 5-line JSON &amp; safety rules</strong></summary>

- **Zero-server sharing**: Clients pointed at the same resolved project directory share one isolated SQLite store. `memweave-mcp --project .` reuses a verified local project daemon if active, or opens the WAL database directly. Windows users can also double-click [Start MemWeave.cmd](<Start MemWeave.cmd>) for Codex.
- **Choosing a launcher**: `--launcher auto` and `--launcher pinned` pin the current executable path; setup refuses to pin ephemeral `uvx` cache paths. Use `memweave setup --project . --launcher uvx --replace` to preview a portable `uvx` registration, then add `--apply` (self-check runs offline locally; your IDE needs `uvx` on `PATH`). For a persistent command on `PATH`, `--launcher portable` equals `--portable`.
- **Preview before replacing & zero keys on disk**: Omit `--apply` to inspect `data_egress` first; conflicting entries are refused by default, and `--replace` updates only the `memweave` entry. Project MCP reads required env vars only from the launching process and **ignores the project's `.env`**. `local` vs `openai` and E5 (384-dim) vs BGE-M3 (1,024-dim) use separate databases—see the [preset guide](docs/LOCAL_PRESETS.md) and [third-party model notices](docs/THIRD_PARTY_MODEL_NOTICES.md).
- **Upgrading**: Run `uv tool upgrade memweave-ai`, or `pip install -U "memweave-ai[local-embed]"` in your virtual environment. When moving from an old checkout, use a clean environment and replace registrations if the executable path changes.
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

Want to **visually inspect real chat/project databases** in your browser, or embed verifiable long-horizon memory into your **chatbot, personal agent, or Python workflow**? Start here:

### 1. Visual White-Box Console: Live-DB `memweave studio` & Zero-Config Demo

- **Inspect your real database (physically read-only by default, opt-in controlled governance)**: Run `memweave studio` from your project root (or `memweave studio --db-path your.sqlite3`). It binds strictly to loopback `127.0.0.1:8765`, opens your browser automatically (`--no-browser`, `--no-verify`, `--port 0` supported), and replays committed WAL prefixes in memory—**zero write-lock contention with active IDEs, `405` on all writes by default, strict same-origin/CSP headers**:
  - **Decisions, Code Staleness & Git Diff**: Live `NEEDS_REVERIFY`/`OK`/`UNKNOWN` badges, slot version chains (`REJECTED_STALE` audits), verbatim turn drawer, and a collapsible read-only `.memweave/decisions.lock.json` team diff bar;
  - **Long-Conversation `as_of` Replay, Knowledge & Global Search**: Auto-discovered tasks/sessions, point-in-time `as_of` snapshots with zero future leakage, `entity_dossiers`, `session_scenes`, and a dedicated **Search** tab spanning all sessions (redacted before excerpting);
  - **Doctor & Redacted Export**: Built-in `data_egress` privacy audit + one-click allowlist-redacted Markdown/JSON audit export, with ZH/EN toggle and optional 3-second auto-refresh;
  - **Opt-in Governance (`memweave studio --project . --allow-write`)**: Project-scoped only (`--db-path` rejected), guarded by a memory-only same-origin CSRF token and 6-layer loopback checks for clean-HEAD reverify, optimistic-lock edits, and `memweave sync`-compatible `RETRACT` tombstones.
- **Zero-config interactive sandbox**: Run `memweave` in any clean folder and open [MemWeave Studio](http://127.0.0.1:8000/) (starts in `fake` demo mode without touching real stores).

### 2. Embed Local Memory in 3 Lines of Python (No HTTP Port)

Install the SDK into your script's virtual environment: `pip install "memweave-ai[local-embed]"` (`uv tool install` isolates the CLI only). Run the first 3 lines to query SQLite directly, or run the full snippet below (verified verbatim offline in [test_readme_examples_contract.py](tests/test_readme_examples_contract.py)) to trace **Coral → Jade corrections, idempotent retries, `needs_reverify` on `src/build.py`, `get_source_turn` rechecks, and `as_of` snapshots**:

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

> Exiting `with` releases SQLite cleanly with no open HTTP port. Need a shared loopback HTTP server, streaming `/chat` consolidation, or PostgreSQL 16 + `pgvector`? Expand below.

<details>
<summary><strong>Expand: Standalone HTTP server commands &amp; 30-second six-step offline check (<code>smoke_local.py --summary</code>)</strong></summary>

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

Connect from other processes with `MemWeaveClient("http://127.0.0.1:8000")`. In `local` mode built-in chat and consolidation endpoints return `503 local_mode_unsupported`; for hosted chat and PostgreSQL 16 + `pgvector`, explicitly enable `openai` mode (see the [preset guide](docs/LOCAL_PRESETS.md)).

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

MemWeave keeps **immutable turns, FTS5 lexical indexes, and optional `sqlite-vec` vectors** inside a single SQLite transaction so indexes never drift from truth. Every recall packet passes tenant/task isolation, obsolete-source filtering, hard `as_of` boundaries, and bounded token packing.

![MemWeave local-first bi-temporal auditable architecture](docs/assets/architecture_en.png)

### Three Modes & Seven Presets in One Glance

| Mode | Where you use it | Data egress & cost |
| --- | --- | --- |
| `local` | IDE project MCP or embedded SQLite | Empty & offline presets are **0 egress, ¥0 API fees**; explicit query/cognitive presets send only authorized snippets to your configured provider |
| `fake` | Run `memweave` in a clean folder for demo | Zero-config simulated sandbox isolated from real stores |
| `openai` | Explicitly configured OpenAI-compatible provider | Chat, embeddings, and consolidation call your configured service (supports PG16 + `pgvector`; does not combine with local presets) |

| What you need | `MEMWEAVE_LOCAL_PRESET` | Model size | Privacy & cost in one line |
| :--- | :--- | :---: | :--- |
| **Exact lookup for paths, commands, ticket IDs** | Empty or `local-fast` | `0 MB` | **100% offline** (SQLite FTS5 BM25, ¥0) |
| **Match rephrased history & engineering context** | `local-hybrid` | `~135 MB` (E5) | **100% offline once cached** (lexical + CPU vector + monotonic backfill, ¥0) |
| **Multi-session synthesis or offline dossiers** | `query-pro*` / `cognitive-*` | `135 MB` / `585 MB` | **Explicit opt-in**: sends queries, candidate snippets, or consolidation windows (`cognitive-offline` retrieves offline) |

![Preset data-egress privacy matrix and unified three-surface contract](docs/assets/presets_egress_en.png)

---

## Supported Coding Agents and MCP Tools

Attach MemWeave to your editor via standard MCP (`POST /mcp` and `memweave-mcp` stdio share **11 tools**, plus **4 static read-only Resources, 6 URI Templates, and 3 read-only Prompts** since `v0.15.1`, supporting protocol dates `2026-07-28` through `2024-11-05`) or project hooks, alongside [MemWeave Studio](http://127.0.0.1:8000/) and [OpenAPI docs](http://127.0.0.1:8000/docs):

| Client / Surface | Integration | Guide |
| :--- | :--- | :--- |
| **Codex** | Windows launcher ([Start MemWeave.cmd](<Start MemWeave.cmd>)) + isolated DB + built-in `memweave hook` (`.codex/hooks.json`) + MCP | [integrations/codex/README.md](integrations/codex/README.md) |
| **Claude Code** | `memweave init --clients claude-code --with-automation`: `.mcp.json` + `.claude/settings.local.json` hooks + `.claude/rules/memweave.md` | [integrations/claude-code/README.md](integrations/claude-code/README.md) |
| **Cursor** | `.cursor/mcp.json` + standalone `.cursor/rules/memweave.mdc` (`alwaysApply` cross-session workflow) | [integrations/cursor/README.md](integrations/cursor/README.md) |
| **Antigravity** | Plugin `v1.0.1` · Project stdio with `memweave init` + `.agents/rules/memweave.md` shared decision history | [integrations/antigravity-plugin/README.md](integrations/antigravity-plugin/README.md) |
| **VS Code / Copilot** | `memweave init --clients vscode --with-rules`: `.vscode/mcp.json` (`servers`/`stdio`) + standalone `.github/instructions/memweave.instructions.md` | — |
| **OpenCode** | `memweave init --clients opencode`: project `opencode.json` (`mcp`/`local`) + safe rule snippet | — |
| **Gemini CLI** | `memweave init --clients gemini-cli`: `.gemini/settings.json` (`mcpServers`) + safe rule snippet | — |
| **WorkBuddy** | `memweave init --clients workbuddy --with-rules`: `.workbuddy/mcp.json` + `.workbuddy/rules/memweave.md` | — |
| **Windsurf / Cline** | `memweave init --clients windsurf,cline`: snippet-only global JSON blocks (never writes outside the project) | — |
| **DeepSeek Harness (`dsh`)** | `memweave init --clients deepseek-harness`: snippet-only `@deepseek-ai/dsh-mcp-client` YAML patch (never edits `$DSH_HOME`) | — |
| **WPS Comate** | `memweave init --clients wps-comate` (`~/.wpscomate/agent/mcp.json` snippet) + all-5-profile dual-mode `.zip` skill pack (zero-egress SQLite fallback) + Comate Studio / `local-hybrid` deploy kit | [integrations/wps-comate/README.md](integrations/wps-comate/README.md) |
| **Python / LangGraph / OpenAI Agents** | 4 zero-key offline runnable scripts (embedded chat, LangGraph node, OpenAI Agents tools, multi-tenant RBAC) | [examples/README.md](examples/README.md) |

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

**Read-only MCP Resources & Prompts (`v0.15.1` · `application/json`)**:

| Surface | Identifier / URI | Purpose |
| :--- | :--- | :--- |
| **Static Resources (4)** | `memweave://decisions/current` · `decisions/stale` · `task/state` · `project/overview` | Read current decisions, Git staleness list, task state, and project overview when project-bound |
| **URI Templates (6)** | `memweave://turns/{turn_id}` · `memweave://scopes/{tenant_id}/{user_id}/{project_id}/{task_id}/...` | Read scoped views or verbatim source turns (4-dim scope lock + `read`-role tenant RBAC) |
| **Read-only Prompts (3)** | `reverify-stale` · `decision-review` · `session-handoff` | Stateless deterministic workflows guiding agents over `memweave://` resources |

</details>

---

## Historical Benchmarks and Real Cost

> No cherry-picking, no hidden bills: the deterministic coding-agent benchmarks (**Ext-2a / Ext-2b**) are 100% reproducible offline at ¥0; the long-conversation cloud QA evaluations below are frozen **`v0.9` results** (`v0.10.0` through `v0.16.0` focused on local hardening, offline retrieval, visual workbench, automatic lifecycle loops, Git team sync, production self-hosting ops, ecosystem packaging, lifecycle compliance, multi-repo workspaces, MCP Resources/Prompts extensions, all-scenario WPS Comate integration, cold-start knowledge preview import, and PR/CI decision staleness gating without rerunning cloud QA).

### 1. Coding-Agent Decision & Anti-Contamination Benchmark (Ext-2a / Ext-2b · ¥0 Offline Reproducible)

Across 5 isolated multi-commit real Git sandbox repositories (`Ext-2a` frozen test split, 64 questions under an identical `1,800`-token budget and shared offline E5 weights), MemWeave was tested head-to-head against Rolling-Window, Plain-BM25, Plain-Vector-RAG, and **Recency-Weighted Vector RAG**:

| Key Metric (Ext-2a `v0.12.0` Blind Baseline) | Window / BM25 / Vector / Recency-Vector | MemWeave (Fast / Hybrid) |
| :--- | :--- | :--- |
| **Obsolete Constraint Contamination ↓** | BM25 / Vector / **Recency-Vector all `9/9` (100% polluted)** | **`0/9` (0% polluted)** with `9/9` active hits |
| **`as_of` Point-in-Time & Future Leakage ↓** | All 4 baselines **`5/5` (100% future leakage)**, `0/5` exact | **`5/5` exact restore, `0/5` future leakage** |
| **Real Git Code Anchor Staleness (`NEEDS_REVERIFY`)** | Unsupported | **`15/15` detections & exact reasons · `0/5` sibling FP · `0/10` false OK** |
| **Optimistic Locks · Idempotency · Citations** | Unsupported | **`5/5` stale writes blocked · `5/5` idempotent · `194/194` verbatim turns** |

![Six baselines under the same token budget across retrieval, code anchors, and latency](docs/assets/coding_ext2_en.png)

- **Honest gap & `v0.12.1` tail-backfill update**: `Ext-2a` also exposed a real `v0.12.0` weakness—on unslotted free-text prose, Plain-Vector-RAG scored `5/5` while `v0.12.0` `local-hybrid` scored `1/5`. In `v0.12.1`, `local-hybrid` added **monotonic empty-context rescue + append-only unused-budget semantic backfill** (isolated from all other presets): on consumed **LoCoMo P0 offline replay**, full question coverage rose from `33/93 (35.48%)` to **`36/93 (38.71%)` (`+3` questions / `+4` sources)** with **0 regression on LongMemEval-S (`69` questions)** and `194/194` byte-identical assembly on `query-pro` and `cognitive-offline`. On non-blind `Ext-2a test` reference, unslotted prose rose to `5/5` and paraphrase to `3/5` (`Ext-2b` hit a lexical ceiling where even Plain-BM25 scored `10/10`, confirming 0 regression and 0 contamination). See [Ext-2a report](docs/BENCHMARKS_CODING_EXT2.md) and [Ext-2b report](docs/BENCHMARKS_CODING_EXT2B.md).

### 2. LongMemEval-S · 50 Unseen Questions (`v0.9` · 100k-Token Conversations)

| Base BM25 (Default) | Offline (¥0 Query LLM) | Full (E5 Dual Cognitive) | QueryOnly-4800 (¥0 Write) |
| :---: | :---: | :---: | :---: |
| `15/50` (30%) | `41/50` (82%) | `43/50` (86%) | **`44/50` (88%)** |

- `QueryOnly-4800` retrieved all labeled turn-level evidence on **41/43** annotated questions (full joint verdicts, statistical intervals, and limitations live in [docs/BENCHMARKS_V09.md](docs/BENCHMARKS_V09.md)).

### 3. LoCoMo `conv-50` · 100 New Questions: 79% Fewer Tokens, Yet Sometimes a Higher Bill?

| Strict Metric | T0 Full Text (23.6k tok) | T1 Early Query | T4 Full-E5 | T5 BGE (¥0 Write) |
| :--- | :---: | :---: | :---: | :---: |
| **Strict Correct / 100** | `79` | `68` | `72` | **`74`** |
| **Reader Input vs Full Text** | Baseline | `−94.86%` | `−78.53%` | **`−78.98%`** |

- Paired difference for `T5` vs `T0`: **`−5 [−13, +3] pp`** (95% CI).
- **The honest cost lesson: prefix caching flips the bill**. On Bailian, **98.87%** of full-text reader input hit prefix cache, leaving `T0` at an estimated **`¥0.233`** per 100 questions vs **`¥0.885`** for `T5` (**`3.80×`**—because the `Listwise Selector` accounted for **94.2%** of retrieval LLM spend with 0 cache hits). Flip the workload to low cache reuse or shifting prefixes (all inputs uncached), and `T5`'s upper bound (**`¥1.398`**) drops well below `T0`'s input-only floor (**`¥2.358`**). **Cutting reader tokens does not automatically cut your bill**—which is why MemWeave defaults to ¥0 offline retrieval first.

![Separate accuracy results, joint verdict and cost reversal with cache reuse](docs/assets/benchmarks_en.png)

---

## Local Performance and Deployment Boundaries

![Local SQLite engine benchmarks, 19.9 s zero-key onboarding breakdown and backend boundaries](docs/assets/performance_en.png)

| Area | Measured Numbers & Honest Boundaries |
| :--- | :--- |
| **Single-Host Warm Latency** | CPU E5 hybrid + offline cognitive retrieval on 10k turns: Auto **`52.2 ms`**, MCP **`84.6 ms`** P95; a separate synthetic SQLite benchmark (3,600 active slots, 2,100 historical versions) hit **`43.8 ms`** P95 for prior-slot selection. Single-host figures only—**not a concurrent QPS SLA**. |
| **Zero-Key Onboarding Timing** | `v0.10.0` measurement in an isolated clean checkout (pre-staged wheels, excluding first network download): venv + editable install + `memweave doctor` + 6-step smoke demo + live SDK round-trip took **`19.934 s`** (0 egress). |
| **Backend & Security Boundary** | `MEMWEAVE_MODE=local` and all 7 presets require **SQLite**; **PostgreSQL 16 + `pgvector`** runs in `fake` / `openai` server mode. Supports single-key `MEMWEAVE_API_KEY` or multi-tenant RBAC via `MEMWEAVE_API_TOKENS` / `MEMWEAVE_API_TOKENS_FILE` (`read` / `write` / `admin` + per-token `tenants` across REST and MCP)—never expose unauthenticated ports publicly (see [SECURITY.md](SECURITY.md)). |
| **Multi-Repo Workspace, MCP Extensions & `v1.0.0` Stability Contract (`v0.14.x`–`v1.0.0`)** | Ships the **`v1.0.0` Production/Stable** API stability contract (freezing the 20-symbol Python SDK + PEP 561 `py.typed`, REST probes + 18 `/api/v1/*` endpoints, MCP 11 Tools / 4 Resources / 6 Templates / 3 Prompts, CLI `--version/-V` + 15 top-level commands + 6 `pg` primary subcommands, `v1` persistence/archive schemas, and 18-label distribution smoke contract; see [API_STABILITY.md](docs/API_STABILITY.md) and [UPGRADING.md](docs/UPGRADING.md)), a dedicated PostgreSQL 16 production operations CLI (`v0.19.0`: `memweave pg status`, standalone idempotent `pg migrate`, zero-binary portable logical `pg backup` / offline `pg backup verify` / single-transaction `pg restore` with `IDENTITY` sequence resets and `--replace-schema` preserving non-MemWeave tables, plus multi-tenant provenance-safe `pg gc` and 9-table/5-FTS/4-vector `pg redact` guarded by schema `USAGE` + `current_schemas` checks, explicit schema-qualified identifiers preventing `public` fallback, dual maintenance + worker-lease locks, and zero DSN or secret echo), leaner default packaging, SDK parity & surface convergence (`v0.18.0`: moves `qdrant-client` to optional `memweave-ai[qdrant]` with a thread-safe zero-dependency `InMemoryVectorStore` fallback for offline `fake` mode; adds `AsyncMemWeaveClient.local()`, MCP Resources/Prompts, exported `TypedDict` payloads, and opt-in idempotent read `max_retries`; adds memory-only Bearer authentication to the `:8000` web workbench with zero persistence; refreshes Cursor, Antigravity, Claude Code & Codex integration guides), a production PostgreSQL 16 foundation & HTTP security boundary (`v0.17.0`: `psycopg[binary,pool]` connection pooling with built-in fallback, versioned `schema_migrations`, lossless partial expression HNSW `pgvector` indexing via `MEMWEAVE_PGVECTOR_DIM` & `iterative_scan`, multi-replica advisory leader leases for `ConsolidationWorker`, default security headers & Studio CSP, streaming `MEMWEAVE_MAX_BODY_BYTES` `413` with `self_bounded_routes` isolation, configurable `MEMWEAVE_RATE_LIMIT_RPM` & heavy-endpoint concurrency `429` limits, strict `MEMWEAVE_CORS_ORIGINS` allowlists, wildcard-tenant gating on `/api/v1/eval/latest`, and explicit read-only `memweave doctor --probe-db`), zero-database PR / CI decision staleness gating (`memweave sync check` + official root [action.yml](action.yml) and read-only [.github/workflows/sync-check.yml](.github/workflows/sync-check.yml), `v0.16.0`), an offline existing-knowledge preview importer (`memweave import`, `v0.15.5`), a private local project registry (`memweave projects`), physically read-only multi-repo Studio (`memweave studio --all` / `--projects`), standard read-only MCP Resources / URI Templates / Prompts (`v0.15.1`), and all-5-profile WPS Comate EDU skill packaging plus `local-hybrid` cloud overlay (`v0.15.2`–`v0.15.4`); zero-dependency SQLite online hot backups/restores and provenance-safe GC/redaction (`backup` / `restore` / `gc` / `redact`); schema-probing `/readyz`, zero-dep Prometheus `/metrics`, prebuilt multi-arch `ghcr.io/zelos02/memweave` images (`linux/amd64`, `linux/arm64` with provenance), plus the non-root [Dockerfile](Dockerfile) and PG16/`pgvector` [docker-compose.yml](docker-compose.yml) (see [deploy/OPERATIONS.md](deploy/OPERATIONS.md)). |
| **CI vs Local Suite Scope** | [GitHub Actions](.github/workflows/ci.yml) runs 7 job definitions / 9 matrix runs: Python 3.11–3.13 SQLite/Qdrant tests, license + 6-surface version parity + `node --check` on all 3 web JS modules, Windows offline contract tests (`test-windows`, including PG offline ops, `v1.0` public API contract freeze & offline upgrade compatibility), zero-egress native `local-embed` vector tests (`test-local-embed`), Docker PostgreSQL 16 + `pgvector` full parity & cross-version upgrade/least-privilege matrix, a live non-root `docker build` container smoke, a live `docker compose` PG16 + HTTP security (`/readyz`/`413`/`429`/RBAC `/metrics`) stack smoke, and automated multi-arch GHCR publishing on release tags. In local `v0.11.0` M1 verification, the `local-embed` and Docker PG16 suites each passed `1,234/1,234` tests (61 explicit `postgres` cases); by `v1.0.0` the Docker PG16 suite reached `2,467/2,467` tests; in `v1.0.1` the API/MCP and PostgreSQL 16 storage layers were modularized behind zero-breakage facades under the frozen `v1.0` contract (with `core/` 47 files and `sqlite_store.py` untouched), expanding Docker PG16 parity to `2,500/2,500` tests with `200/200` byte-identical deterministic BM25 outputs. |

<details>
<summary><strong>Expand: Multi-Repo Workspace, Local Maintenance &amp; Self-Hosted Docker Quick Commands</strong></summary>

```sh
# 1. Multi-repo registry, batch health check & read-only workspace Studio (paths redacted by default; pass --show-paths to display)
memweave projects add . --name atlas-api
memweave projects status --json
memweave studio --all
memweave studio --projects ../atlas-api ../beacon-web

# 2. Online SQLite snapshot, archive verification, and dry-run/forced restore
memweave backup --project . --output daily.tar.gz --include-lock
memweave backup verify daily.tar.gz
memweave restore daily.tar.gz --project . --dry-run
memweave restore daily.tar.gz --project . --force

# 3. Offline SQLite GC (read-only preview by default, provenance-safe + auto pre-GC backup) & zero-residue redaction (no unmasked backup by default)
memweave gc --project . --older-than 90d --json
memweave gc --project . --older-than 90d --apply --json
memweave redact --project . --match-file - --apply --json

# 4. PostgreSQL 16 operations CLI (v0.19.0: status, migrate, portable logical backup/verify/restore, multi-tenant GC & redaction)
memweave pg status --json
memweave pg migrate --dry-run --json
memweave pg backup --output pg-nightly.tar.gz --json
memweave pg backup verify pg-nightly.tar.gz --json
memweave pg gc --older-than 90d --tenant team-a --json
memweave pg redact --tenant team-a --match-file - --json

# 5. Production PG16 + MemWeave stack (replace placeholder tokens first; pull GHCR image or pass --build)
cp deploy/tokens.example.json /path/to/private/tokens.json
MEMWEAVE_PG_PASSWORD="replace-with-strong-password" \
MEMWEAVE_TOKENS_HOST_FILE="/path/to/private/tokens.json" \
docker compose pull && docker compose up -d --no-build
```

See [deploy/OPERATIONS.md](deploy/OPERATIONS.md) for single-container SQLite `docker run`, hardening defaults, and PostgreSQL 16 `pg_dump / pg_restore` drill steps.

</details>

---

<div align="center">

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Apache-2.0 License](LICENSE)

</div>
