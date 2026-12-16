# MemWeave

**Local decision history for coding agents. Recover the latest correction across sessions, revisit an earlier decision and verify the original words.**

Your project switches its build from **Coral to Jade**. A new session should retrieve Jade. An `as_of` query for last week should return only Coral. Both results carry references to the original turns.

[简体中文](README.md) · **English**

[![v0.10.0](https://img.shields.io/badge/version-0.10.0-2055a0.svg)](pyproject.toml)
[![Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-087766.svg)](LICENSE)
[![CI](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml/badge.svg)](https://github.com/Zelos02/MemWeave/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2055a0.svg)](pyproject.toml)
[![MCP · 11 Tools · HTTP & stdio](https://img.shields.io/badge/MCP-11%20Tools%20%C2%B7%20HTTP%20%26%20stdio-a34b15.svg)](src/memweave/api/mcp_server.py)

![Coral to Jade decision correction, concurrency guard and as_of audit](docs/assets/workflow_correction_en.png)

## Three minutes, zero API keys

Start at the repository root in a clean Python 3.11+ virtual environment. The demo uses CPU and SQLite. It needs no model, Docker or cloud account. For an offline install, prepare dependencies and build tools as described in [Contributing](CONTRIBUTING.md).

```sh
python -m pip install -e .
python -B scripts/smoke_local.py --summary
memweave doctor
```

- The demo writes v1 in a temporary directory, corrects it to v2, rejects stale writes and checks that one of four concurrent writers wins. After a cold restart, a new session retrieves Jade, checks its `[turn:…]` source and recovers Coral at the original timestamp. Look for `external_requests=0` and `guard_violations=0` on the last line. Omit `--summary` for JSON.
- `memweave doctor` inspects the current configuration read-only. Add `--json` to see setting sources, budgets, data sent to models and database counts. With no mode configured, it reports the `fake` demo mode. The isolated smoke test sets `local` for itself and leaves your configuration untouched.

## Verify a correction with Python

Start a loopback service from an empty directory without personal configuration. Pick the command for your shell. The demo database stays in this directory.

```sh
# Bash
MEMWEAVE_MODE=local MEMWEAVE_SQLITE_PATH=pearl-demo.sqlite3 memweave --host 127.0.0.1 --port 8000
```

```powershell
$env:MEMWEAVE_MODE = "local"
$env:MEMWEAVE_SQLITE_PATH = "pearl-demo.sqlite3"
memweave --host 127.0.0.1 --port 8000
```

Run the following in a second terminal with the same virtual environment. Each run gets a new task. The two sessions share that task’s history. `expected_version=1` allows the correction only while v1 is current.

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

In `local` mode, MemWeave handles writes and retrieval. Your application generates answers. `client.chat(...)` and `client.consolidate()` require a `fake` or `openai` server. Both return `503 local_mode_unsupported` in `local`. See the [preset guide](docs/LOCAL_PRESETS.md) for explicitly authorized consolidation.

## Choose a retrieval path

| Need | `MEMWEAVE_LOCAL_PRESET` | Data and cost |
|---|---|---|
| Look up filenames, commands and ticket IDs | Empty or `local-fast` | SQLite FTS5 BM25, fully offline |
| Match rephrased descriptions | `local-hybrid` | Local E5 plus keyword search, offline after caching |
| Combine clues across sessions | `query-pro*` / `cognitive-*` | Authorize first. The planner sends questions, selection sends candidate excerpts and consolidation can send history windows and prior facts. |

Asterisks denote families. The [seven presets, overrides and cache guide](docs/LOCAL_PRESETS.md) lists exact names and covers E5 (~135 MB) and BGE-M3 (~585 MB). In `cognitive-offline`, only retrieval is offline. All local presets require SQLite.

![MemWeave v0.10.0 local-first bi-temporal auditable architecture](docs/assets/architecture_en.png)

![Preset data-egress privacy matrix and unified three-surface contract](docs/assets/presets_egress_en.png)

## Connect your tools

[Codex](integrations/codex/README.md) · [Claude Code](integrations/claude-code/README.md) · [Cursor](integrations/cursor/README.md) · [Antigravity](integrations/antigravity-plugin/README.md) · [WPS Comate](integrations/wps-comate/README.md)

On Windows, start with [Start MemWeave.cmd](<Start MemWeave.cmd>). The service exposes [Studio](http://127.0.0.1:8000/), [OpenAPI](http://127.0.0.1:8000/docs) and `POST /mcp`. Run `memweave-mcp` for stdio. Both transports share 11 tools and support protocol dates `2026-07-28`, `2025-11-25`, `2025-06-18`, `2025-03-26` and `2024-11-05`. Use `memweave_recall_context` for evidence and `memweave_get_source_turn` to verify a citation.

## Historical benchmarks and limitations

These are frozen v0.9 experiments. The v0.10.0 engineering checks ran locally without repeating cloud evaluations. Each experiment used a common reader and judge across its arms. Historical configurations differ from today's presets. [Methods, verdicts and limits](docs/BENCHMARKS_V09.md)

### LongMemEval-S · 50 unseen questions

| Base BM25 | Offline | Full | QueryOnly-4800 |
|---:|---:|---:|---:|
| 15/50 | 41/50 | 43/50 | 44/50 |

QueryOnly-4800 delivered all labeled evidence for 41/43 questions with turn-level annotations. Evidence coverage and answer accuracy are separate measures.

### V09-Final · 100 questions across two datasets

**FINAL_FAIL**. Across 50 LongMemEval-S and 50 MemoryAgentBench questions, the preselected Full candidate scored 59/100, tied with QueryOnly at 59/100. Full scored 16/50 on MAB against a threshold of 35. Five empty answers exceeded the maximum of two. The 23 ReDial recommendation questions lacked the `entity2id.json` name mapping and remained in the denominator.

### Citation and time-boundary audit

- Full gave no citations on 16 of the 100 questions. Of the IDs it supplied, 153/153 were visible. Verbatim matches covered 124/153 in the source database and 122/153 in delivered raw turns. Visibility alone cannot establish correctness.
- The longest history had 4,558 `as_of` timestamps × 2 entry points, or 9,116 checks. Across both entry points and all histories, 15,486 checks found zero future leaks at the tested boundaries.

### LoCoMo · 100 new questions on one conversation, conv-50

| Strict scoring | T0 full text | T1 earlier query | T4 Full-E5 | T5 BGE |
|---|---:|---:|---:|---:|
| Correct | 79 | 68 | 72 | 74 |
| Reader input vs full text | Baseline | −94.86% | −78.53% | −78.98% |

The T5 versus T0 paired difference and 95% interval were **−5 [−13, +3] pp**. One conversation cannot establish equivalence across projects.

**Caching can reverse the cost ranking.** On Bailian, prefix cache hits covered over 98% of the full-text reader input (98.87%). At observed usage, retrieval plus answering cost an estimated ¥0.885 for T5 versus ¥0.233 for T0 per 100 questions, a **3.80×** ratio. Across the three retrieval arms, the Listwise Selector accounted for 94.2% of retrieval LLM costs with zero cache hits. Holding outputs fixed and pricing all inputs as misses, the T5 upper bound of ¥1.398 falls below the T0 input-only lower bound of ¥2.358. Reader input savings alone cannot predict the bill.

![Separate accuracy results, joint verdict and cost reversal with cache reuse](docs/assets/benchmarks_en.png)

## Deployment and verification

- On one CPU host with E5 hybrid search and offline cognitive retrieval, warm P95 over 10k turns was **52.2 ms** for Auto and **84.6 ms** for MCP (10 warm-ups and 80 measurements per path). A separate synthetic SQLite test with 3,600 active slots and 2,100 historical versions measured **43.8 ms** P95 for prior-slot selection (8 warm-ups and 60 measurements). These workloads provide no concurrent throughput SLA.
- `MEMWEAVE_MODE=local` requires SQLite. PostgreSQL 16 + `pgvector` uses `fake` / `openai` server mode. Use a trusted, isolated database and keep unauthenticated ports private. Bind identities to scopes and define retention and deletion policies before sharing a deployment.
- [Public CI](.github/workflows/ci.yml) covers basic SQLite/Qdrant on Python 3.11–3.13 and Docker PostgreSQL 16 + `pgvector` parity (57 explicit `postgres` cases). The full `local-embed` suite with ONNX and `sqlite-vec` runs in local isolation.

![Local SQLite engine benchmarks, 19.9 s zero-key onboarding breakdown and backend boundaries](docs/assets/performance_en.png)

[Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Apache-2.0](LICENSE)
