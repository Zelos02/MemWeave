CREATE TABLE IF NOT EXISTS turns (
    turn_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    token_count INTEGER NOT NULL CHECK (token_count >= 0),
    created_at TEXT NOT NULL,
    source_turn_ids TEXT NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS turns_session ON turns (
    tenant_id, user_id, project_id, task_id, session_id, turn_seq DESC
);

CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5 (
    turn_id UNINDEXED, lexemes, identifiers, tokenize = 'unicode61'
);

-- Append-only turns remain authoritative. The auxiliary index stores no source text.
CREATE VIRTUAL TABLE IF NOT EXISTS turns_stem_fts USING fts5 (
    words, content = '', tokenize = 'porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS turns_no_update BEFORE UPDATE ON turns
BEGIN
    SELECT RAISE(ABORT, 'Turns are append-only');
END;

CREATE TRIGGER IF NOT EXISTS turns_no_delete BEFORE DELETE ON turns
BEGIN
    SELECT RAISE(ABORT, 'Turns are append-only');
END;

CREATE TABLE IF NOT EXISTS core_blocks (
    block_id TEXT PRIMARY KEY,
    scope_key TEXT NOT NULL,
    block_type TEXT NOT NULL CHECK (block_type IN ('task_state', 'user_profile')),
    content_json TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    last_source_turn_seq INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (scope_key, block_type)
);

CREATE TABLE IF NOT EXISTS memories (
    memory_id TEXT PRIMARY KEY,
    scope_key TEXT NOT NULL,
    scope_tenant_id TEXT NOT NULL,
    scope_user_id TEXT NOT NULL,
    scope_project_id TEXT NOT NULL,
    scope_task_id TEXT NOT NULL,
    scope_session_id TEXT NOT NULL,
    scope_agent_id TEXT NOT NULL,
    visibility TEXT NOT NULL CHECK (visibility IN ('user', 'task', 'session')),
    memory_type TEXT NOT NULL CHECK (memory_type IN ('preference', 'task_state', 'fact', 'decision')),
    slot_key TEXT,
    content TEXT NOT NULL,
    value_json TEXT,
    version INTEGER NOT NULL CHECK (version > 0),
    status TEXT NOT NULL CHECK (status IN ('active', 'superseded', 'archived')),
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    superseded_by TEXT REFERENCES memories (memory_id) DEFERRABLE INITIALLY DEFERRED,
    source_turn_id TEXT NOT NULL REFERENCES turns (turn_id),
    source_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    created_by TEXT NOT NULL CHECK (created_by IN ('explicit_api', 'explicit_tool', 'sleep_worker')),
    CHECK (memory_type != 'preference' OR visibility = 'user'),
    CHECK (memory_type NOT IN ('task_state', 'decision') OR visibility = 'task'),
    CHECK (memory_type != 'task_state' OR slot_key IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS memories_scope ON memories (scope_tenant_id, scope_user_id, visibility, status);
CREATE INDEX IF NOT EXISTS memories_slot_versions ON memories (scope_key, memory_type, slot_key, version DESC);
CREATE INDEX IF NOT EXISTS memories_source_turn ON memories (source_turn_id);
CREATE UNIQUE INDEX IF NOT EXISTS memories_active_slot ON memories (scope_key, memory_type, slot_key)
    WHERE status = 'active' AND slot_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS memory_sources (
    memory_id TEXT NOT NULL REFERENCES memories (memory_id) ON DELETE CASCADE,
    source_turn_id TEXT NOT NULL REFERENCES turns (turn_id),
    source_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    PRIMARY KEY (memory_id, source_turn_id)
);
CREATE INDEX IF NOT EXISTS memory_sources_turn ON memory_sources (source_turn_id, memory_id);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5 (
    memory_id UNINDEXED, lexemes, identifiers, tokenize = 'unicode61'
);

CREATE TABLE IF NOT EXISTS entity_nodes (
    entity_id TEXT NOT NULL PRIMARY KEY,
    scope_key TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    norm_key TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    UNIQUE (scope_key, norm_key)
);

CREATE TABLE IF NOT EXISTS entity_edges (
    entity_id TEXT NOT NULL REFERENCES entity_nodes (entity_id) ON DELETE CASCADE,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('memory', 'turn')),
    target_id TEXT NOT NULL,
    relation TEXT NOT NULL DEFAULT 'mentions',
    source_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    weight REAL NOT NULL DEFAULT 1.0 CHECK (weight > 0),
    PRIMARY KEY (entity_id, target_kind, target_id)
);

CREATE INDEX IF NOT EXISTS entity_edges_horizon ON entity_edges (entity_id, source_turn_seq);
CREATE INDEX IF NOT EXISTS entity_edges_ordered_horizon
    ON entity_edges (entity_id, source_turn_seq, target_kind, target_id, relation, weight);
CREATE INDEX IF NOT EXISTS entity_edges_target
    ON entity_edges (target_kind, target_id, entity_id, source_turn_seq, relation, weight);

CREATE TABLE IF NOT EXISTS entity_dossiers (
    dossier_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    entity_name TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    source_memory_ids TEXT NOT NULL,
    source_turn_ids TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    dirty INTEGER NOT NULL DEFAULT 0 CHECK (dirty IN (0, 1)),
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, user_id, project_id, task_id, entity_key)
);
CREATE INDEX IF NOT EXISTS entity_dossiers_scope_dirty
    ON entity_dossiers (tenant_id, user_id, project_id, task_id, dirty, entity_key);

CREATE TABLE IF NOT EXISTS session_scenes (
    scene_seq INTEGER PRIMARY KEY,
    scene_id TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    session_date TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    source_turn_ids TEXT NOT NULL,
    content TEXT NOT NULL,
    start_turn_seq INTEGER NOT NULL,
    end_turn_seq INTEGER NOT NULL,
    version INTEGER NOT NULL CHECK (version > 0),
    dirty INTEGER NOT NULL DEFAULT 0 CHECK (dirty IN (0, 1)),
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, user_id, project_id, task_id, session_id)
);
CREATE INDEX IF NOT EXISTS session_scenes_scope_dirty
    ON session_scenes (tenant_id, user_id, project_id, task_id, dirty, end_turn_seq DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS session_scenes_fts USING fts5 (lexemes, identifiers, tokenize = 'unicode61');

CREATE TRIGGER IF NOT EXISTS session_scenes_delete_fts AFTER DELETE ON session_scenes
BEGIN
    DELETE FROM session_scenes_fts WHERE rowid = old.scene_seq;
END;

CREATE TABLE IF NOT EXISTS temporal_spans (
    span_id TEXT NOT NULL PRIMARY KEY,
    scope_key TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK (target_kind IN ('memory', 'turn')),
    target_id TEXT NOT NULL,
    source_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    span_kind TEXT NOT NULL CHECK (span_kind IN ('recorded', 'event')),
    granularity TEXT NOT NULL CHECK (granularity IN ('instant', 'day', 'week', 'month', 'season', 'year', 'range')),
    start_ms INTEGER NOT NULL,
    end_ms INTEGER NOT NULL,
    anchor_text TEXT NOT NULL DEFAULT '',
    CHECK (start_ms <= end_ms)
);

CREATE INDEX IF NOT EXISTS temporal_spans_scope_range
    ON temporal_spans (tenant_id, user_id, project_id, task_id, start_ms, end_ms, source_turn_seq);
CREATE INDEX IF NOT EXISTS temporal_spans_recorded_anchor
    ON temporal_spans (tenant_id, user_id, project_id, task_id, span_kind, source_turn_seq DESC, start_ms DESC,
                       target_kind, target_id);
CREATE INDEX IF NOT EXISTS temporal_spans_target ON temporal_spans (target_kind, target_id);

CREATE TABLE IF NOT EXISTS memory_audit_logs (
    audit_id TEXT PRIMARY KEY,
    action TEXT NOT NULL CHECK (action IN ('ADD', 'UPDATE', 'MERGE', 'DELETE', 'NOOP', 'REJECTED_STALE')),
    target_memory_id TEXT REFERENCES memories (memory_id),
    old_memory_id TEXT REFERENCES memories (memory_id),
    source_turn_id TEXT NOT NULL REFERENCES turns (turn_id),
    source_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    scope_key TEXT NOT NULL,
    slot_key TEXT,
    memory_type TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS memory_audits_scope ON memory_audit_logs (scope_key, memory_type, slot_key, created_at);
CREATE INDEX IF NOT EXISTS memory_audits_source_turn ON memory_audit_logs (source_turn_id);

CREATE TABLE IF NOT EXISTS consolidation_jobs (
    job_id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL UNIQUE REFERENCES turns (turn_id),
    source_turn_seq INTEGER NOT NULL UNIQUE REFERENCES turns (turn_seq),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'done', 'failed')),
    attempts INTEGER NOT NULL CHECK (attempts >= 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    episode_seq INTEGER PRIMARY KEY,
    episode_id TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    start_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    end_turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    created_at TEXT NOT NULL,
    content TEXT NOT NULL,
    token_count INTEGER NOT NULL CHECK (token_count >= 0),
    CHECK (start_turn_seq <= end_turn_seq)
);
CREATE INDEX IF NOT EXISTS episodes_session
    ON episodes (tenant_id, user_id, project_id, task_id, session_id, start_turn_seq, end_turn_seq);

CREATE TABLE IF NOT EXISTS episode_turns (
    episode_id TEXT NOT NULL REFERENCES episodes (episode_id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL REFERENCES turns (turn_id),
    turn_seq INTEGER NOT NULL REFERENCES turns (turn_seq),
    PRIMARY KEY (episode_id, turn_id),
    UNIQUE (episode_id, turn_seq)
);
CREATE INDEX IF NOT EXISTS episode_turns_turn ON episode_turns (turn_id, episode_id);

CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5 (lexemes, identifiers, tokenize = 'unicode61');

CREATE TRIGGER IF NOT EXISTS episodes_delete_fts AFTER DELETE ON episodes
BEGIN
    DELETE FROM episodes_fts WHERE rowid = old.episode_seq;
END;

-- Event identity is shared across agents and sessions within one task.
CREATE TABLE IF NOT EXISTS turn_provenance (
    turn_id TEXT NOT NULL PRIMARY KEY REFERENCES turns (turn_id),
    scope_key TEXT NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN
        ('user_input', 'assistant_checkpoint', 'tool_output', 'human_confirmed', 'unknown')),
    external_event_id TEXT CHECK (length(trim(external_event_id)) BETWEEN 1 AND 128),
    event_time TEXT,
    recorded_by_agent TEXT NOT NULL,
    meta_json TEXT CHECK (meta_json IS NULL OR json_valid(meta_json))
);
CREATE UNIQUE INDEX IF NOT EXISTS provenance_event ON turn_provenance (scope_key, external_event_id)
    WHERE external_event_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS memory_code_anchors (
    anchor_id TEXT NOT NULL PRIMARY KEY,
    memory_id TEXT NOT NULL REFERENCES memories (memory_id) ON DELETE CASCADE,
    scope_key TEXT NOT NULL,
    repo TEXT,
    branch TEXT,
    commit_sha TEXT,
    rel_path TEXT CHECK (length(rel_path) > 0 AND rel_path NOT LIKE '/%' AND rel_path NOT LIKE '%:%'
        AND instr(rel_path, char(92)) = 0 AND ('/' || rel_path || '/') NOT LIKE '%/../%'),
    snippet_hash TEXT,
    test_summary TEXT,
    CHECK (rel_path IS NOT NULL OR commit_sha IS NOT NULL),
    CHECK (snippet_hash IS NULL OR rel_path IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS anchors_memory ON memory_code_anchors (memory_id);
CREATE INDEX IF NOT EXISTS anchors_path ON memory_code_anchors (scope_key, rel_path);
CREATE INDEX IF NOT EXISTS anchors_commit ON memory_code_anchors (scope_key, commit_sha);
