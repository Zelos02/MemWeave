import { createDashboard, providerUsageLabel } from "./dashboard.js?v=0.18.0";

let authToken = "";
const API = "/api/v1";
const PREFS_KEY = "memweave-studio-v0.1";
const DEFAULT_SCOPE = { tenant_id: "default", user_id: "u1", project_id: "p1", task_id: "t1", session_id: "session-a" };
const byId = (id) => document.getElementById(id);
const controls = {
  task: byId("task-select"), session: byId("session-select"), account: byId("scope-button"),
  newSession: byId("new-session"), restart: byId("simulate-restart"), connection: byId("connection-status"),
  chatForm: byId("chat-form"), chatInput: byId("chat-input"), send: byId("send-message"), messages: byId("messages"),
  notice: byId("notice"), followup: byId("followup"), sourceTray: byId("source-tray"), edit: byId("edit-state"),
  editDialog: byId("edit-dialog"), editForm: byId("edit-form"), editVersion: byId("edit-version"),
  editError: byId("edit-error"), slot: byId("slot-key"), value: byId("slot-value"), source: byId("source-select"),
  save: byId("save-state"), scopeDialog: byId("scope-dialog"), scopeForm: byId("scope-form"),
  outboxCount: byId("outbox-count"), outboxFeedback: byId("outbox-feedback"), consolidate: byId("consolidate-now"),
  strategy: byId("strategy-select"), demo: byId("long-demo"),
  profile: byId("profile-select"), profileFollowup: byId("profile-followup"),
  semanticToggle: byId("semantic-check-toggle"), compareButton: byId("run-live-compare"),
};

function readPreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem(PREFS_KEY));
    const savedScope = Object.fromEntries(Object.entries(saved?.scope ?? {}).filter(([key, value]) =>
      Object.hasOwn(DEFAULT_SCOPE, key) && typeof value === "string" && value.length > 0));
    const savedSessions = Object.fromEntries(Object.entries(saved?.sessions ?? {}).filter(([, values]) =>
      Array.isArray(values) && values.length > 0 && values.every((value) => typeof value === "string" && value.length > 0)));
    const strategy = saved?.strategy === "recent_truncate" ? "recent_truncate" : "memweave";
    const profileId = typeof saved?.profileId === "string" ? saved.profileId : null;
    const semanticCheck = typeof saved?.semanticCheck === "boolean" ? saved.semanticCheck : null;
    return { scope: { ...DEFAULT_SCOPE, ...savedScope }, sessions: savedSessions, strategy, profileId, semanticCheck };
  } catch {
    return { scope: { ...DEFAULT_SCOPE }, sessions: {}, strategy: "memweave", profileId: null, semanticCheck: null };
  }
}

const preferences = readPreferences();
const profiles = new Map();
const roundTelemetry = new Map();
let scope = preferences.scope;
let turns = [];
let auditLogs = [];
let coreBlocks = [];
let busy = false;
let profilesLoading = true;
let stateAvailable = false;
let historyRequest = 0;
let historySnapshot = "";
let summaryRequest = 0;
let relationsRequest = 0;
let contextRelations = null;
let editBlocks = [];
let sourceRequest = null;
let sourceTrigger = null;
let sourceScrollTop = null;
let outboxStatus = null;
let outboxRequest = 0;
let consolidating = false;
let outboxAuditChanged = false;
const dashboard = createDashboard({ byId, node, request, sourceButton, onOpen: () => void refreshSummary() });
controls.strategy.value = preferences.strategy;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = text;
  return element;
}

function scopeKey(current = scope) {
  return JSON.stringify([current.tenant_id, current.user_id, current.project_id, current.task_id]);
}

function sessionKey(current = scope) {
  return JSON.stringify([scopeKey(current), current.session_id]);
}

function sessionsFor(current = scope) {
  return preferences.sessions[scopeKey(current)] ?? ["session-a"];
}

function rememberScope() {
  preferences.scope = scope;
  preferences.sessions[scopeKey()] = [...new Set([...sessionsFor(), scope.session_id])];
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(preferences));
  } catch {
    // Session switches still work for the lifetime of this tab.
  }
}

function renderScope() {
  const knownTasks = new Set(["t1", "t2", scope.task_id]);
  const prefix = JSON.stringify([scope.tenant_id, scope.user_id, scope.project_id]);
  for (const key of Object.keys(preferences.sessions)) {
    if (key.startsWith(`${prefix.slice(0, -1)},`)) knownTasks.add(JSON.parse(key)[3]);
  }
  controls.task.replaceChildren(...[...knownTasks].map((task) => new Option(task, task)), new Option("其他任务…", ""));
  controls.task.value = scope.task_id;
  controls.session.replaceChildren(...sessionsFor().map((session) => new Option(session, session)), new Option("按 ID 打开…", ""));
  controls.session.value = scope.session_id;
  controls.account.textContent = `${scope.user_id} / ${scope.project_id}`;
  controls.account.setAttribute("aria-label", `切换工作范围，当前用户 ${scope.user_id}，项目 ${scope.project_id}`);
  byId("audit-task").textContent = scope.task_id;
  byId("active-session").textContent = scope.session_id;
}

function setBusy(value) {
  busy = value;
  for (const control of [controls.task, controls.session, controls.newSession, controls.account, controls.strategy, controls.demo]) {
    control.disabled = value;
  }
  controls.send.disabled = value || profilesLoading;
  controls.chatInput.readOnly = value;
  controls.profile.disabled = value || !profiles.size;
  controls.edit.disabled = value || !stateAvailable || !turns.some((turn) => turn.role === "user");
}

function selectedProfile() {
  return profiles.get(preferences.profileId);
}

function renderProfileCopy() {
  const profile = selectedProfile();
  const copy = profile?.studio;
  controls.profile.title = profile?.description ?? "";
  const emptyState = controls.messages.querySelector(".empty-chat");
  if (emptyState) {
    const description = emptyState.querySelector(".profile-description");
    description.textContent = profile?.description || "在对话中确认任务信息，整理后可在同一任务的其他会话继续使用。";
    const examples = emptyState.querySelector(".profile-examples");
    examples.replaceChildren(...(copy?.examples ?? []).map((prompt) => {
      const button = node("button", "button button-secondary prompt-suggestion");
      button.type = "button";
      button.dataset.prompt = prompt;
      button.title = prompt;
      button.append(node("span", null, prompt));
      return button;
    }));
  }

  const followup = copy?.followup ?? "";
  controls.profileFollowup.textContent = followup;
  controls.profileFollowup.title = followup;
  controls.profileFollowup.setAttribute("aria-label", `填入追问 ${followup}`);
  controls.profileFollowup.dataset.prompt = followup;
  controls.followup.hidden = !followup || !coreBlocks.some((block) => Object.keys(blockFields(block)).length);
  controls.value.placeholder = copy?.state_placeholder || "输入新的字段值";
}

async function loadProfiles() {
  try {
    const data = await request(`${API}/profiles`);
    for (const profile of data.profiles) profiles.set(profile.id, profile);
    if (!profiles.has(data.default_profile_id)) throw new Error("Missing default profile");
    controls.profile.replaceChildren(...[...profiles.values()].map((profile) => new Option(profile.label, profile.id)));
    if (!profiles.has(preferences.profileId)) preferences.profileId = data.default_profile_id;
    controls.profile.value = preferences.profileId;
    if (controls.semanticToggle) {
      controls.semanticToggle.checked = preferences.semanticCheck ?? Boolean(data.semantic_conflict_default);
    }
  } catch {
    profiles.clear();
    controls.profile.replaceChildren(new Option("暂不可用", ""));
  } finally {
    profilesLoading = false;
    renderProfileCopy();
    setBusy(busy);
  }
}

function showNotice(text = "", isError = false) {
  controls.notice.textContent = text;
  controls.notice.hidden = !text;
  controls.notice.dataset.error = String(isError);
}

function connection(state, text) {
  controls.connection.dataset.state = state;
  controls.connection.textContent = text;
}

function detailText(detail, fallback) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((entry) => entry.msg ?? String(entry)).join("，");
  return detail?.reason ?? detail?.message ?? fallback;
}

const authOpen = byId("auth-open");
const authClear = byId("auth-clear");
const authInput = byId("auth-token");
const authDialog = byId("auth-dialog");

function authHeaders(accept) {
  const headers = { Accept: accept };
  if (authToken) headers.Authorization = `Bearer ${authToken}`;
  return headers;
}

function resetAuth() {
  authToken = "";
  authInput.value = "";
  authInput.setCustomValidity("");
  authOpen.textContent = "Bearer 认证";
  authClear.hidden = true;
  delete authOpen.dataset.required;
}

authOpen.addEventListener("click", () => {
  authInput.value = "";
  authDialog.showModal();
  authInput.focus();
});
authInput.addEventListener("input", () => authInput.setCustomValidity(""));
authDialog.addEventListener("close", () => {
  authInput.value = "";
  authInput.setCustomValidity("");
});
byId("auth-cancel").addEventListener("click", () => authDialog.close());
byId("auth-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!/^[A-Za-z0-9._~+/-]+=*$/.test(authInput.value.trim())) {
    authInput.setCustomValidity("请输入不含空格或 Bearer 前缀的令牌。");
    authInput.reportValidity();
    return;
  }
  authToken = authInput.value.trim();
  authInput.value = "";
  authDialog.close();
  authOpen.textContent = "更换令牌";
  delete authOpen.dataset.required;
  authClear.hidden = false;
  // Refresh only the read views. Never resubmit a failed chat or edit.
  const draft = controls.chatInput.value;
  profiles.clear();
  profilesLoading = true;
  void loadProfiles();
  void loadScope(scope, "已更新本页令牌，请手动重试之前的操作。");
  controls.chatInput.value = draft;
});
authClear.addEventListener("click", () => {
  resetAuth();
  location.reload();
});
window.addEventListener("pagehide", resetAuth);

async function readError(response) {
  if (response.status === 401) {
    authOpen.dataset.required = "true";
    authOpen.textContent = "请填写令牌";
    const error = new Error("需要认证（401）。请点击顶部按钮，输入有效的 Bearer 令牌。");
    error.status = response.status;
    showNotice(error.message, true);
    return error;
  }
  const body = await response.json().catch(() => null);
  const error = new Error(detailText(body?.detail, `请求失败（${response.status}）`));
  error.status = response.status;
  return error;
}

async function request(path, { method = "GET", body } = {}) {
  const options = {
    method, cache: "no-store", mode: "same-origin", redirect: "error",
    headers: authHeaders("application/json"),
  };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) throw await readError(response);
  return response.json();
}

function scopedPath(path, current = scope) {
  return `${API}${path}?${new URLSearchParams(current)}`;
}

function taskPath(suffix, current = scope) {
  return `/tasks/${encodeURIComponent(current.task_id)}/${suffix}`;
}

function hideSource(restoreScroll = false) {
  sourceRequest = null;
  controls.sourceTray.hidden = true;
  byId("source-meta").textContent = "";
  byId("source-quote").textContent = "";
  for (const highlighted of controls.messages.querySelectorAll(".is-highlighted")) {
    highlighted.classList.remove("is-highlighted");
  }
  if (restoreScroll && sourceScrollTop != null) controls.messages.scrollTop = sourceScrollTop;
  sourceScrollTop = null;
}

function addMessage(turn, pending = false) {
  controls.messages.querySelector(".empty-chat")?.remove();
  const article = node("article", "message");
  article.dataset.role = turn.role;
  article.dataset.turnId = turn.turn_id ?? "";
  const role = turn.role === "user" ? "你" : turn.role === "assistant" ? "助手" : turn.role;
  const note = pending ? "正在回复" : turn.turn_seq != null ? `轮次 ${turn.turn_seq}` : "";
  article.append(node("div", "message-meta", [role, note].filter(Boolean).join("  /  ")));
  const content = node("div", "message-body", turn.content);
  article.append(content);
  if (turn.role === "assistant") {
    appendSourceLinks(article, turn.source_turn_ids);
  }
  controls.messages.append(article);
  controls.messages.scrollTop = controls.messages.scrollHeight;
  return { article, content };
}

function renderMessages() {
  controls.messages.replaceChildren();
  if (turns.length) {
    for (const turn of turns) addMessage(turn);
  } else {
    controls.messages.append(byId("empty-chat-template").content.cloneNode(true));
  }
  renderProfileCopy();
}

function displayValue(value) {
  if (typeof value === "string") return value;
  return value === undefined ? "" : JSON.stringify(value);
}

function blockFields(block) {
  const content = block?.content_json;
  if (typeof content === "string") {
    try {
      return JSON.parse(content) ?? {};
    } catch {
      return { 内容: content };
    }
  }
  return content ?? {};
}

function slotLabel(key) {
  const desc = selectedProfile()?.recommended_slots?.[key];
  if (!desc) return key;
  return desc.split("（", 1)[0].split("(", 1)[0].trim() || key;
}

function semanticCheckEnabled() {
  return Boolean(controls.semanticToggle?.checked);
}

function renderState() {
  const target = byId("current-state");
  target.replaceChildren();
  if (!stateAvailable) {
    target.append(node("p", "empty-note", "当前无法读取已保存的状态。"));
    return;
  }
  for (const [kind, label] of [["task_state", "任务状态"], ["user_profile", "用户画像"]]) {
    const block = coreBlocks.find((entry) => entry.block_type === kind);
    const section = node("div", "state-block");
    section.dataset.blockType = kind;
    const title = node("div", "block-title", label);
    if (block) {
      title.append(node("span", "block-details", `v${block.version}  /  来源轮次 ${block.last_source_turn_seq}`));
    }
    section.append(title);
    if (block && Object.keys(blockFields(block)).length) {
      const fields = node("dl", "state-fields");
      for (const [key, value] of Object.entries(blockFields(block))) {
        const field = node("div");
        const dt = node("dt", null, slotLabel(key));
        if (dt.textContent !== key) dt.title = key;
        field.append(dt, node("dd", null, displayValue(value)));
        fields.append(field);
      }
      section.append(fields);
    } else {
      section.append(node("p", "empty-note", kind === "task_state" ? "暂无生效的任务状态。" : "暂无生效的用户画像。"));
    }
    target.append(section);
  }
}

function sourceButton(turnId, label = "查看原话", sequence = null) {
  const button = node("button", "text-button", sequence == null ? label : `${label} #${sequence}`);
  button.type = "button";
  button.dataset.sourceTurnId = turnId;
  button.title = turnId;
  button.setAttribute("aria-label", `${button.textContent} (${turnId})`);
  return button;
}

function appendSourceLinks(container, turnIds) {
  if (!turnIds?.length) return;
  const links = node("div", "source-links");
  links.setAttribute("role", "group");
  links.setAttribute("aria-label", "原话来源");
  for (const turnId of new Set(turnIds)) links.append(sourceButton(turnId, `溯源 ${turnId.slice(0, 8)}`));
  container.append(links);
}

function evidenceList(entries) {
  const list = node("ul", "evidence-list");
  for (const item of entries) {
    const row = node("li", "evidence-row");
    const description = node("div");
    const content = item.kind === "core" && item.slot_key ? `${item.slot_key} ${item.content}` : item.content;
    description.append(node("div", "evidence-copy", content));
    const id = item.turn_id ?? item.source_turn_id;
    if (id) description.append(sourceButton(id, "查看原话", item.turn_seq ?? item.source_turn_seq));
    row.append(node("span", "evidence-tag", item.layer ?? item.kind ?? ""), description);
    list.append(row);
  }
  return list;
}

function contributionCell(candidate, lane) {
  const standalone = lane === "rrf" || lane === "rerank";
  const score = candidate[`${lane}_${standalone ? "score" : "rrf"}`];
  const rank = standalone ? null : candidate[`${lane}_rank`];
  const raw = standalone ? null : candidate[`${lane}_score`];
  const cell = node("td");
  const scoreLabel = Number.isFinite(score) ? score.toFixed(5) : "—";
  cell.append(node("span", "score-value", scoreLabel));
  if (Number.isFinite(rank)) cell.append(node("span", "score-rank", `#${rank}`));
  if (Number.isFinite(raw)) cell.title = `检索原始分值 ${raw}`;
  return cell;
}

function renderScores(telemetry) {
  const target = byId("retrieval-scores");
  const count = byId("candidate-count");
  target.replaceChildren();
  count.hidden = !telemetry;
  if (!telemetry) {
    target.append(node("p", "empty-note", "发送消息后查看各检索路的贡献与注入结果。"));
    return;
  }
  const candidates = telemetry.candidates ?? [];
  count.textContent = `${candidates.length} 条候选`;
  if (!candidates.length) {
    target.append(node("p", "empty-note", "本轮没有召回候选。"));
    return;
  }
  const scroll = node("div", "score-table");
  scroll.tabIndex = 0;
  scroll.setAttribute("role", "region");
  scroll.setAttribute("aria-label", "召回候选评分");
  const table = node("table");
  const heading = node("thead");
  const head = node("tr");
  const columns = [
    ["候选与注入", "候选文本与本轮注入标记"],
    ["Dense", "向量检索的 RRF 贡献与排名"],
    ["FTS5", "全文检索的 RRF 贡献与排名"],
    ["RRF", "融合分值"],
  ];
  const scoreLanes = ["dense", "fts", "rrf"];
  if (candidates.some((candidate) => Number.isFinite(candidate.rerank_score))) {
    columns.push(["Rerank", "重排模型的相关性分值"]);
    scoreLanes.push("rerank");
  }
  for (const [label, title] of columns) {
    const column = node("th", null, label);
    column.scope = "col";
    column.title = title;
    head.append(column);
  }
  heading.append(head);
  const body = node("tbody");
  const injectedIds = new Set(telemetry.injected?.map((item) => item.memory_id).filter(Boolean));
  for (const candidate of candidates) {
    const row = node("tr");
    const description = node("th");
    description.scope = "row";
    const label = node("div", "score-text", candidate.content);
    const annotation = node("div", "score-source");
    const isInjected = candidate.injected ?? injectedIds.has(candidate.memory_id);
    const badge = node("span", "injection-mark", isInjected ? "已注入" : "未注入");
    badge.dataset.injected = String(isInjected);
    annotation.append(badge);
    if (candidate.turn_id) annotation.append(sourceButton(candidate.turn_id, "原话", candidate.source_turn_seq));
    description.append(label, annotation);
    row.append(description, ...scoreLanes.map((lane) => contributionCell(candidate, lane)));
    body.append(row);
  }
  table.append(heading, body);
  scroll.append(table);
  target.append(scroll);
}

function renderClarification() {
  const target = byId("clarification-panel");
  const count = byId("clarification-count");
  if (!target || !count) return;
  const telemetry = roundTelemetry.get(sessionKey());
  const report = telemetry?.clarification ?? contextRelations?.clarification ?? null;
  const items = report?.items ?? [];
  target.replaceChildren();
  count.hidden = !items.length;
  if (!items.length) {
    const profile = selectedProfile();
    const note = profile?.proactive_clarification
      ? "当前上下文无检测到冲突或前置缺口。"
      : "切换到「校园办事咨询」或「校园项目协作」Profile 后，将自动启用双层冲突检测与主动澄清。";
    target.append(node("p", "empty-note", note));
    return;
  }
  count.textContent = `${items.length} 项待澄清`;
  const kindLabels = {
    slot_conflict: "槽位互斥",
    value_conflict: "数值冲突",
    version_ambiguity: "版本歧义",
    missing_prerequisite: "前置条件缺口",
    semantic_conflict: "隐性语义冲突",
  };
  const detectorLabels = { l1_rules: "L1 白盒规则", l2_semantic: "L2 语义审核" };
  for (const item of items) {
    const card = node("article", "clarification-card");
    card.dataset.severity = item.severity ?? "high";
    const head = node("div", "clarification-head");
    head.append(
      node("strong", "clarification-title", item.title),
      node("span", "clarification-badge", kindLabels[item.kind] ?? item.kind),
      node("span", "clarification-tier", detectorLabels[item.detector] ?? item.detector),
    );
    card.append(head);
    if (item.detail) card.append(node("p", "clarification-detail", item.detail));
    if (item.question) {
      const qBox = node("div", "clarification-question");
      qBox.append(node("span", null, `主动追问：${item.question}`));
      card.append(qBox);
    }
    appendSourceLinks(card, item.source_turn_ids);
    target.append(card);
  }
}

function renderContextRelations() {
  const target = byId("context-relations-panel");
  const count = byId("relations-count");
  if (!target || !count) return;
  target.replaceChildren();
  const chains = contextRelations?.version_chains ?? [];
  const dossiers = contextRelations?.dossiers ?? [];
  const scenes = contextRelations?.scenes ?? [];
  const total = chains.length + dossiers.length + scenes.length;
  count.hidden = !total;
  if (!total) {
    target.append(node("p", "empty-note", "暂无跨轮版本演化链、实体档案或跨会话主题摘要。"));
    return;
  }
  count.textContent = `${chains.length} 链 / ${dossiers.length} 实体 / ${scenes.length} 主题`;
  for (const chain of chains) {
    const card = node("article", "chain-card");
    const title = node("div", "chain-title");
    title.append(
      node("strong", null, chain.label || chain.slot_key),
      node("span", "relation-chip", `${chain.version_count} 个版本`),
    );
    const steps = node("ol", "chain-steps");
    for (const ver of chain.versions ?? []) {
      const li = node("li", "chain-step");
      li.dataset.status = ver.status;
      li.append(
        node("span", "chain-ver", `v${ver.version}`),
        node("span", "chain-val", displayValue(ver.value ?? ver.content)),
        historyStatus(ver.status, ver.status === "active" ? "生效" : "已替代"),
      );
      if (ver.source_turn_id) li.append(sourceButton(ver.source_turn_id, "原话", ver.source_turn_seq));
      steps.append(li);
    }
    card.append(title, steps);
    target.append(card);
  }
  for (const dossier of dossiers.slice(0, 3)) {
    const card = node("article", "chain-card");
    const title = node("div", "chain-title");
    title.append(node("strong", null, dossier.entity_name), node("span", "relation-chip", "实体档案"));
    const pts = (dossier.summary_json?.profile_points ?? []).map((p) => p.text).join("；");
    card.append(title, node("p", "clarification-detail", pts));
    target.append(card);
  }
  for (const scene of scenes.slice(0, 3)) {
    const card = node("article", "chain-card");
    const isTopic = typeof scene.session_id === "string" && scene.session_id.startsWith("topic:");
    const title = node("div", "chain-title");
    title.append(node("strong", null, scene.title), node("span", "relation-chip", isTopic ? "跨会话主题" : "会话情景"));
    card.append(title, node("p", "clarification-detail", scene.content));
    target.append(card);
  }
}

async function refreshContextRelations(current = scope, query = "") {
  const token = ++relationsRequest;
  try {
    const profileId = selectedProfile()?.id;
    const data = await request(`${API}/context/relations`, {
      method: "POST",
      body: {
        ...current,
        query,
        enable_semantic_check: semanticCheckEnabled(),
        ...(profileId ? { profile_id: profileId } : {}),
      },
    });
    if (token !== relationsRequest || current !== scope) return;
    contextRelations = data;
    renderClarification();
    renderContextRelations();
  } catch {
    if (token !== relationsRequest || current !== scope) return;
    contextRelations = null;
    renderClarification();
    renderContextRelations();
  }
}

async function runLiveCompare() {
  const panel = byId("live-compare-panel");
  if (!panel || !controls.compareButton || busy) return;
  const candidateQuery = controls.chatInput.value.trim()
    || [...turns].reverse().find((t) => t.role === "user")?.content?.trim()
    || "";
  if (!candidateQuery) {
    panel.replaceChildren(node("p", "empty-note", "请先在左侧输入问题或发送至少一条消息，再执行现场对比。"));
    return;
  }
  controls.compareButton.disabled = true;
  controls.compareButton.textContent = "对比中…";
  panel.replaceChildren(node("p", "empty-note", `正在对「${candidateQuery.slice(0, 36)}」只读双跑 MemWeave 与 Recent-Truncate…`));
  try {
    const profileId = selectedProfile()?.id;
    const data = await request(`${API}/context/compare`, {
      method: "POST",
      body: {
        ...scope,
        message: candidateQuery,
        enable_semantic_check: semanticCheckEnabled(),
        ...(profileId ? { profile_id: profileId } : {}),
      },
    });
    panel.replaceChildren();
    panel.append(node("p", "compare-query", `对比问题：${data.query}`));
    const grid = node("div", "compare-grid");
    for (const [key, title] of [["memweave", "MemWeave（分层记忆 + 冲突澄清）"], ["recent_truncate", "Recent-Truncate（滑动窗口基线）"]]) {
      const item = data[key];
      const card = node("article", "compare-card");
      card.dataset.variant = key;
      const head = node("div", "chain-title");
      head.append(
        node("strong", null, title),
        node("span", "relation-chip", `${item.prompt_tokens} tok`),
      );
      const metrics = node("div", "compare-metrics");
      metrics.append(
        node("span", null, `冲突/缺口：${item.conflict_count + item.missing_count} 项`),
        node("span", null, `注入证据：${item.injected_count} 条`),
        node("span", null, `首字：${item.ttft_ms} ms`),
      );
      const reply = node("p", "compare-reply", item.reply || "（空回复）");
      card.append(head, metrics, reply);
      grid.append(card);
    }
    panel.append(grid);
  } catch (error) {
    panel.replaceChildren(node("p", "budget-warning", `现场对比失败：${error.message}`));
  } finally {
    controls.compareButton.disabled = false;
    controls.compareButton.textContent = "现场对比";
  }
}

function renderEvidence() {
  const target = byId("evidence");
  const count = byId("injected-count");
  const telemetry = roundTelemetry.get(sessionKey());
  target.replaceChildren();
  renderClarification();
  renderScores(telemetry);
  dashboard.renderUsage(telemetry);
  count.hidden = !telemetry;
  if (!telemetry) {
    target.append(node("p", "empty-note", "发送消息后查看模型实际收到的上下文。"));
    return;
  }
  const injected = telemetry.injected ?? [];
  count.textContent = `${injected.length} 条注入`;
  const mode = node("div", "mode-line");
  const names = { current: "当前值", as_of: "指定时点", history: "变更历史" };
  mode.append(node("span", null, `自动检索（${names[telemetry.query_mode] ?? telemetry.query_mode}）`));
  const layers = Object.entries(telemetry.layers ?? {}).map(([layer, tokens]) => `${layer} ${tokens}`);
  if (layers.length) {
    const limit = telemetry.history_budget == null ? "" : `历史配额 ${Math.max(0, telemetry.history_budget)}  /  `;
    if (telemetry.usage?.tool_tokens) layers.push(`工具 ${telemetry.usage.tool_tokens}`);
    mode.append(node("span", null, `${limit}${layers.join("  /  ")} tokens`));
  }
  target.append(mode);
  if (telemetry.provider_usage) {
    target.append(node("p", "provider-usage", providerUsageLabel(telemetry.provider_usage)));
  }
  for (const warning of telemetry.budget_warnings ?? []) target.append(node("p", "budget-warning", warning));
  if (injected.length) target.append(evidenceList(injected));
  else target.append(node("p", "empty-note", "本轮未注入历史证据。"));
}

const timeLabel = new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });

function historyStatus(status, label = status) {
  const tag = node("span", "status-tag", label);
  tag.dataset.status = status;
  return tag;
}

function memoryLabel(memory) {
  return displayValue(memory?.value ?? memory?.content);
}

function auditTimestamp(value, label = "") {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return null;
  const timestamp = node("time", null, label + timeLabel.format(date));
  timestamp.dateTime = date.toISOString();
  timestamp.title = timestamp.dateTime;
  return timestamp;
}

function renderOldVersion(memory, id, open) {
  const details = node("details", "old-version");
  details.dataset.auditId = id;
  details.open = open;
  const summary = node("summary", null, memory.version == null ? "旧版本" : `旧版本 v${memory.version}`);
  const value = node("div", "old-version-content", memory.content ?? memoryLabel(memory));
  const provenance = node("div", "old-version-times");
  if (memory.status) provenance.append(historyStatus(memory.status));
  const valid = auditTimestamp(memory.valid_from, "生效 ");
  const expired = auditTimestamp(memory.valid_to, "失效 ");
  if (valid) provenance.append(valid);
  if (expired) provenance.append(expired);
  details.append(summary, value, provenance);
  if (memory.source_turn_id) details.append(sourceButton(memory.source_turn_id, "查看旧版本原话", memory.source_turn_seq));
  return details;
}

function renderHistory() {
  const target = byId("history");
  const expanded = new Set([...target.querySelectorAll(".old-version[open]")].map((item) => item.dataset.auditId));
  target.replaceChildren();
  if (!auditLogs.length) {
    const label = stateAvailable ? "确认任务信息后，整理记录和写入原话会出现在这里。" : "当前无法读取变更记录。";
    target.append(node("p", "empty-note", label));
    return;
  }
  const labels = { ADD: "写入", UPDATE: "更正", DELETE: "失效", NOOP: "无变更", REJECTED_STALE: "拒绝过期写入" };
  const origins = { explicit_api: "显式保存", explicit_tool: "对话工具", sleep_worker: "后台整理", consolidation_worker: "后台整理" };
  const list = node("ol", "timeline");
  const events = [...auditLogs].sort((left, right) => String(left.created_at).localeCompare(String(right.created_at)));
  for (const event of events) {
    const entry = node("li");
    entry.dataset.action = event.action;
    const memory = event.memory ?? event.target_memory;
    const previous = event.old_memory;
    const summary = node("div", "history-main");
    const action = node("span", "action-badge", event.action);
    action.title = labels[event.action] ?? event.action;
    summary.append(action);
    const slot = memory?.slot_key ?? previous?.slot_key ?? event.slot_key;
    if (slot) summary.append(node("span", null, slot));
    if (event.action === "UPDATE" && previous) {
      summary.append(node("span", "history-value", `${memoryLabel(previous)} → ${memoryLabel(memory)}`));
      const status = previous.status ?? "superseded";
      summary.append(historyStatus(status, `旧值 ${status}`));
    } else if (memory ?? previous) {
      const shown = memory ?? previous;
      summary.append(node("span", "history-value", memoryLabel(shown)));
      if (shown.status) summary.append(historyStatus(shown.status));
    }
    entry.append(summary);
    const metadata = node("div", "history-line");
    const timestamp = auditTimestamp(event.created_at);
    if (timestamp) metadata.append(timestamp);
    if (event.source_turn_id) metadata.append(sourceButton(event.source_turn_id, "查看原话", event.source_turn_seq));
    if (memory?.version != null) metadata.append(node("span", null, `v${memory.version}`));
    if (origins[event.created_by]) metadata.append(node("span", null, origins[event.created_by]));
    entry.append(metadata);
    if (event.reason) entry.append(node("p", "history-reason", event.reason));
    if (previous?.memory_id && (event.action === "UPDATE" || event.action === "DELETE")) {
      const id = event.audit_id ?? `${event.action}:${event.source_turn_id}:${previous.memory_id}`;
      entry.append(renderOldVersion(previous, id, expanded.has(id)));
    }
    list.append(entry);
  }
  target.append(list);
}

async function refreshHistory(current = scope) {
  const requestId = ++historyRequest;
  const data = await request(scopedPath(taskPath("history", current), current));
  if (current !== scope || requestId !== historyRequest) return;
  const snapshot = JSON.stringify(data);
  if (stateAvailable && snapshot === historySnapshot) return;
  historySnapshot = snapshot;
  coreBlocks = data.core_blocks ?? [];
  auditLogs = data.audit_logs ?? [];
  stateAvailable = true;
  renderState();
  renderHistory();
  renderProfileCopy();
  setBusy(busy);
}

async function refreshSummary(current = scope) {
  const id = ++summaryRequest;
  try {
    const data = await request(scopedPath("/sessions/summary", current));
    if (current === scope && id === summaryRequest) dashboard.renderSummary(data.summary);
  } catch {
    if (current === scope && id === summaryRequest) dashboard.renderSummary(null, "暂时无法读取本会话的摘要。");
  }
}

function renderOutbox() {
  const current = outboxStatus;
  const running = current?.running > 0 ? `，${current.running} 项正在整理` : "";
  const failed = current?.failed > 0 ? `，${current.failed} 项失败` : "";
  const label = current ? `${current.pending} 项待整理${running}${failed}` : "无法读取待整理队列";
  if (controls.outboxCount.textContent !== label) controls.outboxCount.textContent = label;
  controls.consolidate.disabled = consolidating || !current;
  controls.consolidate.textContent = consolidating ? "正在整理…" : "立即整理";
}

function setOutboxStatus(data) {
  if (!outboxStatus || outboxStatus.done !== data.done || outboxStatus.failed !== data.failed) {
    outboxAuditChanged = true;
  }
  outboxStatus = data;
  renderOutbox();
}

async function refreshOutbox() {
  const id = ++outboxRequest;
  try {
    const data = await request(`${API}/admin/consolidation-status`);
    if (id === outboxRequest) setOutboxStatus(data);
  } catch {
    if (id === outboxRequest) {
      outboxStatus = null;
      renderOutbox();
    }
  }
}

async function watchOutbox() {
  if (document.hidden || busy || consolidating) return;
  await refreshOutbox();
  if (busy || consolidating || !outboxAuditChanged) return;
  outboxAuditChanged = false;
  try {
    await Promise.all([refreshHistory(), refreshSummary()]);
  } catch {
    outboxAuditChanged = true;
  }
}

async function runConsolidation() {
  if (consolidating || !outboxStatus) return;
  consolidating = true;
  ++outboxRequest;
  renderOutbox();
  controls.outboxFeedback.hidden = true;
  try {
    const profileId = selectedProfile()?.id;
    const data = await request(`${API}/admin/consolidate`, {
      method: "POST", body: profileId ? { profile_id: profileId } : undefined,
    });
    setOutboxStatus(data);
    if (!busy) {
      outboxAuditChanged = false;
      await Promise.all([refreshHistory(), refreshSummary(), refreshContextRelations()]).catch(() => { outboxAuditChanged = true; });
    }
    controls.outboxFeedback.textContent = `本次处理 ${data.processed ?? 0} 个整理任务。`;
    controls.outboxFeedback.dataset.error = "false";
  } catch (error) {
    controls.outboxFeedback.textContent = `整理失败。${error.message}`;
    controls.outboxFeedback.dataset.error = "true";
  } finally {
    consolidating = false;
    controls.outboxFeedback.hidden = false;
    renderOutbox();
    void watchOutbox();
  }
}

async function refreshTurns(current = scope) {
  const data = await request(scopedPath("/turns", current));
  turns = data.turns ?? [];
  renderMessages();
}

async function loadScope(next, label = "") {
  setBusy(true);
  hideSource();
  showNotice();
  scope = next;
  rememberScope();
  renderScope();
  turns = [];
  coreBlocks = [];
  auditLogs = [];
  stateAvailable = false;
  controls.followup.hidden = true;
  controls.chatInput.value = "";
  controls.messages.replaceChildren(node("p", "empty-note", "正在读取会话…"));
  byId("current-state").replaceChildren(node("p", "empty-note", "正在读取任务状态…"));
  byId("history").replaceChildren(node("p", "empty-note", "正在读取变更记录…"));
  dashboard.renderSummary(null, "正在读取会话摘要…");
  contextRelations = null;
  renderClarification();
  renderContextRelations();
  void refreshSummary();
  void refreshContextRelations();
  renderEvidence();
  connection("loading", "正在连接");
  const [conversation, history] = await Promise.allSettled([refreshTurns(), refreshHistory()]);
  if (conversation.status === "rejected") {
    controls.messages.replaceChildren(node("p", "empty-note", "无法读取已保存的会话。"));
  }
  if (history.status === "rejected") {
    renderState();
    renderHistory();
  }
  const failure = [conversation, history].find((result) => result.status === "rejected");
  connection(failure ? "error" : "online", failure ? "连接异常" : "已连接");
  showNotice(failure ? `读取失败。${failure.reason.message}` : label, Boolean(failure));
  setBusy(false);
  void watchOutbox();
}

async function loadLongDemo() {
  if (busy) return;
  setBusy(true);
  showNotice();
  controls.demo.textContent = "正在加载场景演示…";
  try {
    const profileId = selectedProfile()?.id;
    const scenario = (profileId === "campus_service" || profileId === "project_collab") ? profileId : "general";
    const data = await request(`${API}/admin/demo`, {
      method: "POST",
      body: { ...scope, scenario, ...(profileId ? { profile_id: profileId } : {}) },
    });
    const demoScope = { ...scope, ...data.scope };
    if (data.telemetry) roundTelemetry.set(sessionKey(demoScope), data.telemetry);
    const labelMap = {
      campus_service: "已加载「校园办事咨询」多轮变更与冲突演示。直接发送预填问题，查看冲突告警、主动追问与原话溯源。",
      project_collab: "已加载「校园项目协作」预算/行程/离线约束冲突演示。直接发送预填问题，查看冲突告警与版本演化链。",
      general: "已加载一段独立的离线长对话。发送预填问题，查看当前策略的上下文用量。",
    };
    await loadScope(demoScope, labelMap[data.scenario ?? scenario] ?? labelMap.general);
    controls.chatInput.value = data.suggested_question ?? "";
    if (scenario === "general") dashboard.show();
    controls.chatInput.focus({ preventScroll: true });
  } catch (error) {
    showNotice(`无法加载场景演示。${error.message}`, true);
  } finally {
    controls.demo.textContent = "一键场景演示";
    setBusy(false);
  }
}

async function openSource(trigger) {
  const toolResultId = trigger.dataset.toolResultId;
  const recordId = toolResultId ?? trigger.dataset.sourceTurnId;
  const resource = toolResultId ? "tool-results" : "turns";
  const label = toolResultId ? "工具结果" : "原话";
  const current = scope;
  const lookup = Symbol();
  sourceRequest = lookup;
  const isLatest = () => current === scope && sourceRequest === lookup;
  try {
    const record = await request(scopedPath(`/${resource}/${encodeURIComponent(recordId)}`, current));
    if (!isLatest()) return;
    const scrollTop = sourceScrollTop ?? controls.messages.scrollTop;
    hideSource();
    sourceScrollTop = scrollTop;
    sourceTrigger = trigger;
    const turnId = toolResultId ? record.source_turn_id : record.turn_id;
    const message = [...controls.messages.querySelectorAll("[data-turn-id]")].find((entry) => entry.dataset.turnId === turnId);
    byId("source-heading").textContent = toolResultId ? "已保存的工具结果" : "引用原话";
    byId("source-meta").textContent = toolResultId
      ? `${record.tool_name} / 来源轮次 ${record.source_turn_seq} / ${record.result_id}`
      : `${record.session_id} / 轮次 ${record.turn_seq} / ${record.turn_id}`;
    byId("source-quote").textContent = record.content;
    controls.sourceTray.hidden = false;
    if (message) {
      message.classList.add("is-highlighted");
      message.scrollIntoView({ block: "nearest" });
    }
    controls.sourceTray.focus({ preventScroll: true });
    controls.sourceTray.scrollIntoView({ block: "nearest" });
  } catch (error) {
    if (!isLatest()) return;
    if (!toolResultId && error.status === 404) {
      hideSource(true);
      showNotice("当前任务无法查看这条原话。跨任务继承的偏好仍可使用。");
      return;
    }
    showNotice(`无法打开${label}。${error.message}`, true);
  }
}

async function streamChat(message, onEvent) {
  const response = await fetch(`${API}/chat/stream`, {
    method: "POST",
    mode: "same-origin", redirect: "error", cache: "no-store",
    headers: { ...authHeaders("text/event-stream"), "Content-Type": "application/json" },
    body: JSON.stringify({
      ...scope,
      message,
      strategy: controls.strategy.value,
      profile_id: selectedProfile()?.id,
      enable_semantic_check: semanticCheckEnabled(),
    }),
  });
  if (!response.ok) throw await readError(response);
  if (!response.body) throw new Error("服务没有返回流式响应。");

  function dispatch(frame) {
    let event = "message";
    const data = [];
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    }
    if (data.length) onEvent(event, JSON.parse(data.join("\n")));
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator = /\r?\n\r?\n/.exec(buffer);
      while (separator) {
        dispatch(buffer.slice(0, separator.index));
        buffer = buffer.slice(separator.index + separator[0].length);
        separator = /\r?\n\r?\n/.exec(buffer);
      }
      if (done) break;
    }
    if (buffer.trim()) dispatch(buffer);
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function putTurn(turn, sourceTurnIds) {
  if (turn?.turn_id && !turns.some((entry) => entry.turn_id === turn.turn_id)) {
    if (!turn.source_turn_ids && sourceTurnIds?.length) turn = { ...turn, source_turn_ids: sourceTurnIds };
    turns.push(turn);
    addMessage(turn);
  }
}

async function sendMessage(event) {
  event.preventDefault();
  const message = controls.chatInput.value;
  if (!message.trim() || busy || profilesLoading) return;
  setBusy(true);
  hideSource();
  showNotice();
  controls.chatInput.value = "";
  roundTelemetry.delete(sessionKey());
  renderEvidence();
  const previousIds = new Set(turns.map((turn) => turn.turn_id));
  let draft = null;
  let draftStatus = null;
  let storedUserTurn = false;
  let done = false;
  try {
    await streamChat(message, (type, data) => {
      if (type === "error") throw new Error(detailText(data.detail, "本轮响应失败。"));
      if (type === "user_turn") {
        putTurn(data);
        storedUserTurn = true;
      }
      if (type === "status" && data.phase === "tool_call") {
        draft ??= addMessage({ role: "assistant", content: "" }, true);
        if (data.reset_draft) draft.content.replaceChildren();
        if (!draftStatus) {
          draftStatus = node("p", "message-status");
          draftStatus.setAttribute("role", "status");
          draft.article.append(draftStatus);
        }
        const isLookup = data.tools?.some((tool) => ["get_task_history", "get_source_turns", "get_source_turn"].includes(tool));
        draftStatus.textContent = isLookup ? "正在回查任务历史与原话…" : "正在处理本轮请求…";
        controls.messages.scrollTop = controls.messages.scrollHeight;
      }
      if (type === "delta") {
        draft ??= addMessage({ role: "assistant", content: "" }, true);
        draftStatus?.remove();
        draftStatus = null;
        draft.content.append(data.text);
        controls.messages.scrollTop = controls.messages.scrollHeight;
      }
      if (type === "telemetry" || (type === "done" && data.telemetry)) {
        roundTelemetry.set(sessionKey(), type === "telemetry" ? data : data.telemetry);
        renderEvidence();
      }
      if (type === "done") {
        draft?.article.remove();
        putTurn(data.user_turn);
        const telemetry = data.telemetry ?? roundTelemetry.get(sessionKey());
        putTurn(data.assistant_turn, telemetry?.source_turn_ids);
        done = true;
      }
    });
    if (!done) throw new Error("响应已中断。请确认已保存的消息后重试。");
  } catch (error) {
    draft?.article.remove();
    try {
      await refreshTurns();
      storedUserTurn ||= turns.some((turn) => !previousIds.has(turn.turn_id) && turn.role === "user" && turn.content === message);
    } catch {
      if (!turns.length) renderMessages();
    }
    if (!storedUserTurn) controls.chatInput.value = message;
    showNotice(error.message, true);
  }
  try {
    await refreshHistory();
  } catch (error) {
    stateAvailable = false;
    renderState();
    if (done) showNotice(`已保存对话，读取任务状态失败。${error.message}`, true);
  } finally {
    setBusy(false);
    controls.chatInput.focus({ preventScroll: true });
    void refreshSummary();
    void refreshContextRelations(scope, message);
    void watchOutbox();
  }
}

function editVersion() {
  return editBlocks.find((block) => block.block_type === "task_state")?.version ?? 0;
}

function openEdit() {
  const sources = turns.filter((turn) => turn.role === "user").reverse();
  if (!sources.length || busy) return;
  editBlocks = coreBlocks;
  controls.source.replaceChildren(...sources.map((turn) => new Option(`#${turn.turn_seq} ${turn.content}`, turn.turn_id)));
  controls.editVersion.textContent = `当前状态版本 v${editVersion()}。保存时会校验来源轮次。`;
  controls.editError.hidden = true;
  controls.save.disabled = false;
  const fields = Object.keys(blockFields(editBlocks.find((block) => block.block_type === "task_state")));
  controls.slot.value = fields.length === 1 ? fields[0] : "";
  controls.value.value = "";
  controls.editDialog.showModal();
  controls.value.focus();
}

async function saveState(event) {
  event.preventDefault();
  if (busy) return;
  const turn = turns.find((entry) => entry.turn_id === controls.source.value);
  const slot = controls.slot.value.trim();
  const raw = controls.value.value.trim();
  if (!turn || !slot || !raw) {
    controls.editError.textContent = "请输入字段和值，并选择来源原话。";
    controls.editError.hidden = false;
    return;
  }
  let value = raw;
  try { value = JSON.parse(raw); } catch { /* Plain text is a valid value. */ }

  setBusy(true);
  controls.save.disabled = true;
  controls.editError.hidden = true;
  let updated = false;
  try {
    await request(`${API}${taskPath("state")}`, {
      method: "PATCH",
      body: {
        ...scope, slot_key: slot, value, expected_version: editVersion(), profile_id: selectedProfile()?.id,
        source_turn_id: turn.turn_id, source_turn_seq: turn.turn_seq,
      },
    });
    updated = true;
    controls.editDialog.close();
    await refreshHistory();
    showNotice("任务状态已保存。");
  } catch (error) {
    if (updated) {
      stateAvailable = false;
      renderState();
      showNotice(`已保存任务状态，读取更新失败。${error.message}`, true);
    } else if (error.status === 409) {
      controls.editError.textContent = `保存被拒绝。${error.message} 请关闭编辑窗口后重新选择来源原话。`;
      controls.editError.hidden = false;
      await refreshHistory().catch(() => {});
    } else {
      controls.editError.textContent = `无法保存任务状态。${error.message}`;
      controls.editError.hidden = false;
    }
  } finally {
    setBusy(false);
    controls.save.disabled = false;
  }
}

function openScopeEditor(focusId = "scope-user") {
  byId("scope-user").value = scope.user_id;
  byId("scope-project").value = scope.project_id;
  byId("scope-task").value = scope.task_id;
  byId("scope-session").value = scope.session_id;
  controls.scopeDialog.showModal();
  byId(focusId).focus();
}

function selectTask(next) {
  const sessionIds = sessionsFor(next);
  return loadScope({ ...next, session_id: sessionIds.at(-1) });
}

controls.chatForm.addEventListener("submit", sendMessage);
controls.consolidate.addEventListener("click", runConsolidation);
controls.demo.addEventListener("click", loadLongDemo);
controls.profile.addEventListener("change", () => {
  preferences.profileId = controls.profile.value;
  rememberScope();
  renderProfileCopy();
  renderState();
  void refreshContextRelations();
});
controls.semanticToggle?.addEventListener("change", () => {
  preferences.semanticCheck = semanticCheckEnabled();
  rememberScope();
  const lastQuery = [...turns].reverse().find((t) => t.role === "user")?.content ?? "";
  void refreshContextRelations(scope, lastQuery);
});
controls.compareButton?.addEventListener("click", () => void runLiveCompare());
controls.strategy.addEventListener("change", () => {
  preferences.strategy = controls.strategy.value;
  rememberScope();
});
window.setInterval(watchOutbox, 2000);
document.addEventListener("visibilitychange", watchOutbox);
controls.chatInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing && !busy) {
    event.preventDefault();
    controls.chatForm.requestSubmit();
  }
});
controls.edit.addEventListener("click", openEdit);
controls.editForm.addEventListener("submit", saveState);
byId("cancel-edit").addEventListener("click", () => controls.editDialog.close());
controls.account.addEventListener("click", () => openScopeEditor());
byId("cancel-scope").addEventListener("click", () => controls.scopeDialog.close());
controls.scopeForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const next = {
    ...scope,
    user_id: byId("scope-user").value.trim(),
    project_id: byId("scope-project").value.trim(),
    task_id: byId("scope-task").value.trim(),
    session_id: byId("scope-session").value.trim(),
  };
  if (next.user_id && next.project_id && next.task_id && next.session_id) {
    controls.scopeDialog.close();
    void loadScope(next);
  }
});
controls.task.addEventListener("change", () => {
  if (!controls.task.value) {
    controls.task.value = scope.task_id;
    openScopeEditor("scope-task");
    return;
  }
  void selectTask({ ...scope, task_id: controls.task.value });
});
controls.session.addEventListener("change", () => {
  if (!controls.session.value) {
    controls.session.value = scope.session_id;
    openScopeEditor("scope-session");
    return;
  }
  void loadScope({ ...scope, session_id: controls.session.value });
});
controls.newSession.addEventListener("click", () => {
  const sessions = sessionsFor();
  let index = sessions.length;
  const sessionName = () => index < 26 ? `session-${String.fromCharCode(97 + index)}` : `session-${index + 1}`;
  while (sessions.includes(sessionName())) index += 1;
  void loadScope({ ...scope, session_id: sessionName() }, "已新建会话。");
});
controls.restart.addEventListener("click", () => {
  try { sessionStorage.setItem("memweave-studio-reloading", "1"); } catch { /* Reload still works. */ }
  location.reload();
});
byId("close-source").addEventListener("click", () => {
  hideSource(true);
  const focusTarget = sourceTrigger?.isConnected ? sourceTrigger : controls.chatInput;
  focusTarget.focus({ preventScroll: true });
});
document.addEventListener("click", (event) => {
  const prompt = event.target.closest("[data-prompt]");
  if (prompt && !busy) {
    controls.chatInput.value = prompt.dataset.prompt;
    controls.chatInput.focus();
  }
  const source = event.target.closest("[data-source-turn-id], [data-tool-result-id]");
  if (source) void openSource(source);
});

let reloaded = false;
try {
  reloaded = sessionStorage.getItem("memweave-studio-reloading") === "1";
  sessionStorage.removeItem("memweave-studio-reloading");
} catch { /* Storage is optional. */ }
void loadProfiles();
void loadScope(scope, reloaded ? "已重新连接，并读取已保存的会话和任务状态。" : "");
