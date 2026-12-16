# Contributing to MemWeave

Use Python 3.11–3.13 in a fresh virtual environment. From a checkout, install the package and select the extras you need.

|Use case|Install|
|---|---|
|SQLite keyword search and CLI|`python -m pip install -e .`|
|Tests and lint|`python -m pip install -e ".[dev]" ruff`|
|CPU embeddings and tests|`python -m pip install -e ".[dev,local-embed]"`|
|PostgreSQL contract tests|`python -m pip install -e ".[dev,postgres]"`|

Prepare wheels and build dependencies in advance for air-gapped work. Use `--no-index --find-links WHEELHOUSE` with pip. Prepare the [offline model cache](docs/LOCAL_PRESETS.md) separately. Run tests in an isolated checkout without a personal configuration, service credentials or existing user databases.

```sh
python -B scripts/smoke_local.py --summary
python -m compileall -q src tests integrations
ruff check --select E9,F63,F7,F82 src tests integrations
python -m pytest -q
python -m eval.phase4 --fixture
```

For both database backends, start a disposable PostgreSQL 16 instance with pgvector, set `MEMWEAVE_TEST_PG_DSN` in the test process to that isolated database, and run `python -m pytest -q` again. Allow the test role to create test schemas and the vector extension. Never point tests at production. For the extended run, install both extras and provide `MEMWEAVE_TEST_EMBED_CACHE`, `MEMWEAVE_TEST_BGE_CACHE` and `MEMWEAVE_TEST_RERANK_CACHE` where available. Check skips with `-rs`.

Include a focused regression test and the commands you ran. Check default local recall, source visibility, stale updates and historical reads for storage or retrieval changes. Keep English and Chinese examples executable and aligned. Label historical benchmark populations and costs. Regenerate both languages with `python scripts/render_readme_charts.py` when figures change.

Review the diff and new files before submitting. Exclude credentials, environment files, private paths, local databases, model caches, logs, conversation exports and data you cannot redistribute. Use the [private security process](SECURITY.md) for security issues. Contributions are subject to the [Apache License 2.0](LICENSE).
