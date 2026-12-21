const I18N = {
  "zh": {
    "project": "项目",
    "allProjects": "全部项目",
    "workspace": "项目总览",
    "workspaceTitle": "项目总览",
    "workspaceIntro": "检查每个项目的决策、代码变更和同步状态。各仓库的记忆独立保存。",
    "cross": "跨仓搜索",
    "crossTitle": "跨仓搜索",
    "crossIntro": "在可读取项目的默认任务中搜索。点击结果中的原话或版本链进入对应项目。",
    "crossHint": "输入关键词搜索所有项目",
    "crossMore": "只显示部分结果，请缩小搜索范围。",
    "skippedProjects": "无法搜索的项目数",
    "project_count": "项目数",
    "healthy_count": "可读取",
    "stale_decisions": "需复核",
    "drift_projects": "同步有差异",
    "drift": "同步差异",
    "missing_db": "缺少数据库",
    "missing_dir": "目录已移走",
    "unreadable": "无法读取",
    "openProject": "进入项目",
    "unregistered": "未登记",
    "verifyHintShort": "破折号表示未核验或无锁文件。单仓修改请使用",
    "redactedSource": "工作区隐藏敏感内容和本机路径。",
    "task": "任务",
    "readonly": "只读快照",
    "writeMode": "受控可写",
    "search": "全局搜索",
    "searchTitle": "全局搜索",
    "searchIntro": "在所选任务的全部会话中查找决策、历史记忆和原话。",
    "findText": "输入关键词，跨会话搜索",
    "findStart": "输入关键词开始搜索",
    "kindAll": "全部",
    "kindDecisions": "决策",
    "kindMemories": "记忆",
    "kindTurns": "原话",
    "reverify": "确认复核",
    "update": "更正",
    "retract": "撤回",
    "reason": "审计备注（可选）",
    "newText": "更正后的决策",
    "paths": "代码路径（每行一条，留空移除全部锚点）",
    "bindHint": "仅可绑定已提交的文件。新版本不会沿用旧片段摘要。",
    "verifyHint": "请先核对下列代码。确认后将保留正文，把全部锚点绑定到当前 HEAD，移除旧片段摘要。",
    "withdrawHint": "撤回后该决策会从当前列表消失。历史版本会保留，团队同步将导出撤回标记。",
    "verificationDisabled": "Git 核验已关闭。可更正正文或撤回，如需复核请启用 Git 核验。",
    "confirmationRequired": "上一版未经人工确认。请先更正或复核，确认内容后再撤回。",
    "preview": "预览更正",
    "confirmUpdate": "确认更正",
    "confirmRetract": "确认撤回",
    "confirmReverify": "确认并绑定 HEAD",
    "back": "返回修改",
    "noPaths": "不绑定代码路径，核验状态将为证据不足。",
    "saved": "操作已保存",
    "busy": "正在提交…",
    "badInput": "请检查内容、长度和路径。请勿输入控制字符。",
    "conflict": "该版本已变化，请刷新后重新核对。当前版本",
    "dirty": "代码未提交、文件缺失或无法核验。请先提交代码，或更正、撤回决策。",
    "writeError": "无法确认写入结果。请检查项目服务，刷新后核对版本。",
    "syncOK": "与 Git 团队清单一致",
    "syncOpen": "Git 团队清单有差异",
    "syncInvalid": "无法验证 Git 团队清单，请在终端检查。",
    "syncLive": "请切回项目默认任务的实时视图比对 Git 清单。",
    "syncHint": "按钮只复制命令。请在项目终端先审阅差异，再决定是否执行。",
    "syncCopied": "命令已复制",
    "in_sync": "已同步",
    "only_in_local": "仅本地",
    "only_in_git": "仅 Git",
    "diverged": "内容冲突",
    "retracted_in_git": "Git 已撤回",
    "retracted_in_local": "本地已撤回",
    "excluded": "未纳入同步",
    "refresh": "刷新快照",
    "auto": "自动刷新",
    "autoHint": "每 3 秒检查一次数据库指纹",
    "decisions": "编程决策",
    "timeline": "对话与知识",
    "doctor": "隐私与导出",
    "tabs": "工作区",
    "close": "关闭",
    "lang": "切换为英文",
    "decisionTitle": "决策与代码核验",
    "timelineTitle": "长对话与知识档案",
    "doctorTitle": "隐私体检与审计导出",
    "decisionIntro": "检查当前约束与代码锚点，沿版本记录追溯决策依据。",
    "timelineIntro": "按会话浏览原话，或回到某个时点检查当时生效的记忆。",
    "doctorIntro": "本页只检查启动进程的公开选项和本地缓存，不读取项目密钥。",
    "on": "已开启",
    "off": "已关闭",
    "gitOn": "Git 核验已开启",
    "gitOff": "Git 核验已关闭",
    "ALL": "全部",
    "NEEDS_REVERIFY": "需要复核",
    "OK": "核验通过",
    "UNKNOWN": "证据不足",
    "active_decisions": "活跃决策",
    "turns": "原话总数",
    "audits": "审计事件",
    "rejected_stale": "拒绝陈旧写入",
    "history": "历史版本",
    "slotHint": "搜索槽位、决策或当前值",
    "messageHint": "搜索记忆或原话",
    "empty": "暂无匹配记录",
    "emptyHelp": "可尝试切换任务或调整筛选条件。",
    "noScope": "库中还没有任务",
    "noSlot": "无槽位",
    "copy": "复制核验提示词",
    "copied": "核验提示词已复制",
    "copyManually": "选择并手动复制",
    "chain": "版本演化链",
    "source": "查看原话",
    "sourceNote": "本机逐字原话可能包含私密信息，请勿直接分享。",
    "events": "写入审计",
    "noCode": "无代码锚点",
    "value": "当前值",
    "time": "事件时间",
    "from": "生效于",
    "previous": "上一页",
    "next": "下一页",
    "more": "载入更多",
    "now": "当前实时视图",
    "past": "历史快照",
    "asOf": "回放时点",
    "sessions": "全部会话",
    "session": "会话",
    "replayNote": "只显示此时点及以前的原话和当时生效的记忆。当前知识摘要在回放期间隐藏。",
    "memories": "生效记忆",
    "messages": "原话流",
    "entity_dossiers": "实体档案",
    "session_scenes": "主题场景",
    "noKnowledge": "还没有可用的离线巩固结果。",
    "missing": "旧库缺少部分附表，相应信息可能为空。未执行迁移。",
    "loading": "正在读取本地快照…",
    "unavailable": "无法读取快照。请检查数据库和 WAL 是否完整，或稍后刷新。",
    "notFound": "当前任务或时点没有这条原话。",
    "egress": "数据外发范围",
    "scopeNotice": "控制台全程在本机运行。以下为当前进程配置可能产生的外发，不代表其他助手的实际配置或发送记录。",
    "offline": "当前配置未启用外发模块",
    "invalid": "配置无法判定",
    "models": "本地模型缓存",
    "ready": "校验通过",
    "absent": "缺失或校验未通过",
    "config": "配置来源",
    "mode": "模式",
    "preset": "本地预设",
    "env": "进程环境",
    "default": "默认值",
    "export": "下载脱敏审计报告",
    "exportHint": "报告仅含匿名标识、时间、版本、计数和核验结果。不会导出原话、自由文本或路径。分享前仍请自行复核。",
    "download": "下载",
    "user_input": "用户输入",
    "human_confirmed": "人工确认",
    "tool_output": "工具输出",
    "assistant_checkpoint": "助手记录",
    "unknown": "来源未知",
    "user": "用户",
    "assistant": "助手",
    "traces": "关联原话",
    "chat": "提示词与上下文",
    "embedding": "文档和查询",
    "consolidation": "原话、摘要与记录",
    "planner": "问题",
    "listwise": "问题与候选片段",
    "observer": "原话窗口与关联槽位",
    "reflector": "事实与观察摘要",
    "adaptive_hop": "问题与选定证据",
    "rerank": "问题与候选文档"
  },
  "en": {
    "project": "Project",
    "allProjects": "All Projects",
    "workspace": "Overview",
    "workspaceTitle": "Project overview",
    "workspaceIntro": "Review decisions, code changes and sync status. Each project keeps its own memory.",
    "cross": "Search projects",
    "crossTitle": "Search projects",
    "crossIntro": "Search the default task in each available project. Open a source or history to visit its project.",
    "crossHint": "Search across projects",
    "crossMore": "Showing partial results. Narrow your search to see more.",
    "skippedProjects": "Unavailable projects",
    "project_count": "Projects",
    "healthy_count": "Available",
    "stale_decisions": "To reverify",
    "drift_projects": "Out of sync",
    "drift": "Sync issues",
    "missing_db": "No database",
    "missing_dir": "Missing folder",
    "unreadable": "Unreadable",
    "openProject": "Open project",
    "unregistered": "Unregistered",
    "verifyHintShort": "A dash means no check or lock file. To edit one project, run",
    "redactedSource": "The workspace hides sensitive content and local paths.",
    "task": "Task",
    "readonly": "Read-only",
    "writeMode": "Write-enabled",
    "search": "Search",
    "searchTitle": "Global search",
    "searchIntro": "Find decisions, past memories and messages across all sessions of this task.",
    "findText": "Search across sessions",
    "findStart": "Enter a keyword to begin",
    "kindAll": "All",
    "kindDecisions": "Decisions",
    "kindMemories": "Memories",
    "kindTurns": "Messages",
    "reverify": "Reverify",
    "update": "Edit",
    "retract": "Withdraw",
    "reason": "Audit note (optional)",
    "newText": "Revised decision",
    "paths": "Code paths (one per line, clear to remove all anchors)",
    "bindHint": "Only committed files can be linked. Old snippet hashes will be removed.",
    "verifyHint": "Review the listed code first. Confirming keeps the text and links all anchors to HEAD, removing old snippet hashes.",
    "withdrawHint": "This removes the decision from the active list. History is kept and team sync exports a withdrawal.",
    "verificationDisabled": "Git checks are off. You can edit text or withdraw. Enable checks to reverify.",
    "confirmationRequired": "The last version lacks human confirmation. Edit or reverify it before withdrawing.",
    "preview": "Preview change",
    "confirmUpdate": "Confirm change",
    "confirmRetract": "Confirm withdrawal",
    "confirmReverify": "Confirm and link to HEAD",
    "back": "Back to edit",
    "noPaths": "No code paths will be linked. Verification will be Unknown.",
    "saved": "Change saved",
    "busy": "Saving…",
    "badInput": "Check text, length and paths. Remove control characters.",
    "conflict": "This version has changed. Refresh and check the current version",
    "dirty": "Uncommitted, missing or unverifiable files. Commit first, edit the decision or withdraw it.",
    "writeError": "The result could not be confirmed. Check the project service and refresh to verify the version.",
    "syncOK": "In sync with Git",
    "syncOpen": "Git team differences",
    "syncInvalid": "Cannot verify the Git ledger. Check it in your terminal.",
    "syncLive": "Switch to the default project task in live view to compare with Git.",
    "syncHint": "These buttons copy commands. Review the differences in your project terminal before applying changes.",
    "syncCopied": "Command copied",
    "in_sync": "In sync",
    "only_in_local": "Local only",
    "only_in_git": "Git only",
    "diverged": "Conflicts",
    "retracted_in_git": "Withdrawn in Git",
    "retracted_in_local": "Withdrawn locally",
    "excluded": "Excluded",
    "refresh": "Refresh",
    "auto": "Auto-refresh",
    "autoHint": "Check the database fingerprint every 3 seconds",
    "decisions": "Decisions",
    "timeline": "Conversations",
    "doctor": "Privacy",
    "tabs": "Workspace",
    "close": "Close",
    "lang": "Switch to Chinese",
    "decisionTitle": "Decisions & code checks",
    "timelineTitle": "Conversations & knowledge",
    "doctorTitle": "Privacy & audit exports",
    "decisionIntro": "Review active decisions, compare code anchors and follow each change back to its source.",
    "timelineIntro": "Browse messages by session or inspect the memories in force at an earlier time.",
    "doctorIntro": "This view checks public process settings and local caches without reading project secrets.",
    "on": "On",
    "off": "Off",
    "gitOn": "Git checks on",
    "gitOff": "Git checks off",
    "ALL": "All",
    "NEEDS_REVERIFY": "Recheck",
    "OK": "Verified",
    "UNKNOWN": "Unknown",
    "active_decisions": "Active",
    "turns": "Messages",
    "audits": "Audit events",
    "rejected_stale": "Stale writes rejected",
    "history": "Past versions",
    "slotHint": "Find a slot, decision or value",
    "messageHint": "Search memories or messages",
    "empty": "No matching records",
    "emptyHelp": "Switch tasks or adjust the filters.",
    "noScope": "No tasks yet",
    "noSlot": "No slot",
    "copy": "Copy review prompt",
    "copied": "Review prompt copied",
    "copyManually": "Select and copy manually",
    "chain": "Version history",
    "source": "View source",
    "sourceNote": "Verbatim local messages may contain private data. Review before sharing.",
    "events": "Write audit",
    "noCode": "No code anchors",
    "value": "Value",
    "time": "Event time",
    "from": "Effective",
    "previous": "Previous",
    "next": "Next",
    "more": "More",
    "now": "Live view",
    "past": "Historical snapshot",
    "asOf": "Replay time",
    "sessions": "All sessions",
    "session": "Session",
    "replayNote": "Messages stop at this instant. Only memories in force then are shown. Current summaries are hidden.",
    "memories": "Effective memories",
    "messages": "Messages",
    "entity_dossiers": "Entity dossiers",
    "session_scenes": "MemScenes",
    "noKnowledge": "No offline summaries are available yet.",
    "missing": "Some optional tables are absent. No migrations were performed.",
    "loading": "Reading local snapshot…",
    "unavailable": "Snapshot unavailable. Check the database and WAL, or refresh later.",
    "notFound": "This source is unavailable in the current task or snapshot.",
    "egress": "Data egress",
    "scopeNotice": "Studio stays on this device. This list describes potential egress for the current process settings, not other agents or past traffic.",
    "offline": "No egress modules enabled",
    "invalid": "Configuration unknown",
    "models": "Local model caches",
    "ready": "Validated",
    "absent": "Absent or invalid",
    "config": "Configuration",
    "mode": "Mode",
    "preset": "Local preset",
    "env": "Process environment",
    "default": "Default",
    "export": "Download a redacted audit",
    "exportHint": "Only pseudonyms, timestamps, versions, counts and verification results are exported. Messages, free text and paths are excluded. Review before sharing.",
    "download": "Download",
    "user_input": "User input",
    "human_confirmed": "Confirmed",
    "tool_output": "Tool output",
    "assistant_checkpoint": "Assistant record",
    "unknown": "Unknown source",
    "user": "User",
    "assistant": "Assistant",
    "traces": "Source messages",
    "chat": "Prompts and context",
    "embedding": "Documents and queries",
    "consolidation": "Messages, summaries and records",
    "planner": "Questions",
    "listwise": "Questions and candidate excerpts",
    "observer": "Conversation windows and related slots",
    "reflector": "Facts and summaries",
    "adaptive_hop": "Questions and selected evidence",
    "rerank": "Questions and candidates"
  }
};

const $ = id => document.getElementById(id);
const state = {
  project: "", projects: [],
  language: navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en",
  tab: "decisions", scope: "", status: "ALL", session: "", time: "", auto: false,
  q: "", kind: "all", page: 0, selection: null, fingerprint: "", database: "", loading: false
};
let access = {allow_write:false};
const globalView = () => access.mode === "workspace" && !state.project;
const writable = () => access.allow_write && state.scope === access.write_scope && !state.time;
const icons = {
  workspace: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  lock: "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3",
  refresh: "M20 9a8 8 0 1 0 0 6m0-11v5h-5",
  decisions: "M6 8h12M6 13h12M6 18h7M4 3h16v18H4z",
  timeline: "M4 4h16v13H9l-5 4zM8 9h8m-8 4h5",
  doctor: "M12 2l8 3v6q0 7-8 11-8-4-8-11V5zM8 11l3 3 5-5",
  history: "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2",
  copy: "M9 9h12v12H9zM5 15H3V3h12v2",
  go: "M5 12h14m-6-6 6 6-6 6",
  OK: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 5-6",
  NEEDS_REVERIFY: "M12 3 2 21h20zM12 10v4m0 3v.1",
  UNKNOWN: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M9 9a3 3 0 1 1 4 3q-1 .5-1 2m0 3v.1",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
  git: "M7 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4M7 21a2 2 0 1 0 0-4 2 2 0 0 0 0 4M7 7v10m10-10a2 2 0 1 0 0-4 2 2 0 1 0 0 4M17 7q0 7-6 7t-4 3",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  archive: "M3 4h18v4H3zM5 8v12h14V8m-9 4h4",
  close: "M6 6l12 12M6 18 18 6"
};
const pageSize = 20;
let generation = 0, drawerVersion = 0, debounce, toastTimer;
const t = key => Object.hasOwn(I18N[state.language], key) ? I18N[state.language][key] : key;
const date = value => value ? new Date(value).toLocaleString(state.language === "zh" ? "zh-CN" : "en-GB",
  {year:"numeric",month:"short",day:"numeric",hour:"2-digit",minute:"2-digit",second:"2-digit",hour12:false}) : "—";
function node(tag, cls = "", text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = String(text);
  return el;
}
function box(cls, ...items) {
  const el = node("div", cls);
  el.append(...items);
  return el;
}
function icon(name) {
  const ns = document.querySelector(".brand svg").namespaceURI;
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "ico");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", icons[name] || icons.archive);
  svg.append(path);
  return svg;
}
function label(el, text, image) {
  el.replaceChildren(...(image ? [icon(image)] : []), node("span", "", text));
  return el;
}
function button(text, image, action, cls = "") {
  const el = label(node("button", cls), text, image);
  el.type = "button";
  el.addEventListener("click", action);
  return el;
}
function badge(text, tone = "", image) {
  return label(node("span", "badge " + tone), text, image);
}
function option(key, text) {
  const el = node("option", "", text);
  el.value = key;
  return el;
}
function select(title, options, value, changed) {
  const el = node("select");
  el.setAttribute("aria-label", title);
  el.append(...options);
  el.value = value;
  el.addEventListener("change", () => changed(el.value));
  return el;
}
function panel(title, symbol) {
  const el = node("section", "panel");
  el.append(label(node("h2"), title, symbol));
  return el;
}
function empty(message = "emptyHelp") {
  return box("empty", icon("archive"), node("strong", "", t("empty")), node("p", "", t(message)));
}
function api(route, params = {}) {
  const query = new URLSearchParams();
  if (state.project) query.set("workspace_project",state.project);
  if (state.scope) query.set("scope", state.scope);
  for (const [k,v] of Object.entries(params)) if (v !== "" && v != null) query.set(k, v);
  return "/api/studio/" + route + "?" + query.toString();
}
async function read(route, params = {}) {
  const response = await fetch(api(route, params), {mode:"same-origin", cache:"no-store", credentials:"omit", redirect:"error"});
  if (!response.ok) throw new Error(response.status === 404 ? "notFound" : "unavailable");
  return response.json();
}
function dismiss() {
  drawerVersion++;
  if ($("drawer").open) $("drawer").close();
  $("detail").replaceChildren();
}
function drawer(title) {
  const id = ++drawerVersion;
  $("drawerTitle").textContent = title;
  $("detail").replaceChildren(node("p", "", t("loading")));
  if (!$("drawer").open) $("drawer").showModal();
  $("drawer").scrollTop = 0;
  return id;
}
function trace(uid, compact = false) {
  const text = compact ? t("source") : "[turn:" + uid + "]";
  const el = button(text, compact ? "timeline" : "go", () => source(uid), compact ? "" : "link trace");
  el.title = uid;
  return el;
}
function meta(x) {
  return box("meta", badge(t(x.source_type || "unknown")), node("span", "", x.recorded_by_agent || x.session_id || ""),
    node("span","date",date(x.created_at || x.valid_from)));
}
async function source(uid) {
  const id = drawer(t("source"));
  try {
    const x = await read("turns/" + encodeURIComponent(uid), {as_of:state.time});
    if (id !== drawerVersion) return;
    const quote = node("div","quote",x.content);
    quote.tabIndex = -1;
    $("detail").replaceChildren(node("code","","[turn:" + x.turn_id + "]"), meta(x),
      node("small","",t("session") + " · " + x.session_id + " · " + t(x.role)),
      quote, node("p","hint alert",t(state.project ? "redactedSource" : "sourceNote")));
    if (x.event_time) $("detail").append(node("p","",t("time") + " · " + date(x.event_time)));
    quote.focus();
  } catch (e) {
    if (id === drawerVersion) $("detail").textContent = t(e.message === "notFound" ? "notFound" : "unavailable");
  }
}
async function chain(item) {
  const id = drawer(t("chain"));
  try {
    const data = await read("slots/selected/history", {slot_id:item.slot_id,as_of:state.time});
    if (id !== drawerVersion) return;
    $("detail").replaceChildren(node("h3","",data.slot_key));
    const list = box("");
    for (const v of data.versions) {
      const chip = badge("v" + v.version, "info");
      list.append(box("rail", box("meta",chip, date(v.valid_from)),
        node("div","body",v.tombstone ? "RETRACT" : v.content), trace(v.source_turn_id)));
    }
    $("detail").append(list, node("h3","",t("events")));
    for (const a of data.audits) {
      const mark = badge(a.operation, a.action === "REJECTED_STALE" ? "warn" : "");
      $("detail").append(box("record",box("meta",mark,date(a.created_at)),node("p","",a.reason),trace(a.source_turn_id)));
    }
    if (!data.available.memory_audit_logs) $("detail").append(node("p","",t("missing")));
  } catch {
    if (id === drawerVersion) $("detail").textContent = t("unavailable");
  }
}
function toast(key) {
  $("toast").textContent = t(key);
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 2200);
}
async function copyPrompt(text, message = "copied") {
  try {
    await navigator.clipboard.writeText(text);
    toast(message);
  } catch {
    drawer(t("copyManually"));
    const field = node("textarea");
    field.readOnly = true;
    field.value = text;
    field.setAttribute("aria-label", t("copyManually"));
    $("detail").replaceChildren(field);
    field.select();
  }
}
function decision(x) {
  const article = node("article","card");
  article.dataset.status = x.verification;
  const tag = badge(t(x.verification),x.verification,x.verification);
  tag.title = x.verification;
  article.append(box("meta", tag, node("h2","",x.slot_key || t("noSlot")), badge("v"+x.version,"info"),
    node("span","date",t("from")+" · "+date(x.valid_from))), node("div","body",x.content));
  if (x.value != null && x.value !== x.content) {
    article.append(node("div","value", t("value")+"  "+JSON.stringify(x.value,null,2)));
  }
  const info = box("anchors",badge(t(x.source_type)),node("span","",x.recorded_by_agent || "—"));
  if (x.event_time) info.append(node("span","",t("time")+" · "+date(x.event_time)));
  info.append(icon("git"));
  for (const path of x.paths) info.append(node("code","",path));
  for (const commit of x.commit_sha) info.append(node("code","",commit));
  if (!x.paths.length && !x.commit_sha.length) info.append(t("noCode"));
  article.append(info);
  if (x.reasons.length) article.append(node("div","changes",x.reasons.join(" · ")));
  const actions = box("actions");
  if (x.slot_id) actions.append(button(t("chain"),"history",()=>chain(x)));
  actions.append(trace(x.source_turn_id,true),button(t("copy"),"copy",()=>copyPrompt(x.prompt),"primary"));
  article.append(actions);
  if (writable() && x.slot_id && x.slot_key !== "[redacted]") {
    const governance = box("actions write-actions");
    for (const action of ["reverify","update","retract"]) {
      if (action === "reverify" && (x.verification !== "NEEDS_REVERIFY" || !access.git_verify_enabled)) continue;
      const control = button(t(action),action === "reverify" ? "OK" : null,
        () => govern(x, action), action === "retract" ? "danger" : "review");
      control.dataset.action = action;
      governance.append(control);
    }
    article.append(governance);
  }
  return article;
}
function govern(x, action) {
  if (!writable()) return;
  const id = drawer(t(action));
  const scope = state.scope, editing = action === "update";
  const detail = $("detail");
  const summary = box("meta",node("h3","",x.slot_key),badge("v"+x.version,"info"));
  const before = node("div","quote",x.content);
  const report = node("div","hint alert");
  report.setAttribute("role","alert");
  report.hidden = true;
  const warn = message => { report.textContent = message; report.hidden = false; };
  const text = node("textarea","edit-text");
  text.maxLength = 2000;
  text.value = x.content === "[redacted]" ? "" : x.content;
  const paths = node("textarea","edit-paths");
  paths.value = access.git_verify_enabled ? x.paths.join("\n") : "";
  const note = node("input");
  note.maxLength = 400;
  function field(key, control) {
    const label = node("label","",t(key));
    control.autocomplete = "off";
    control.spellcheck = false;
    label.append(control);
    return label;
  }
  function edit() {
    detail.replaceChildren(summary,before,field("newText",text));
    if (access.git_verify_enabled) detail.append(field("paths",paths));
    detail.append(node("p","hint",t(access.git_verify_enabled?"bindHint":"verificationDisabled")),
      field("reason",note),report,box("actions",button(t("preview"),"go",preview,"primary")));
    text.focus();
  }
  function preview() {
    const payload = {scope,slot_key:x.slot_key,memory_id:x.memory_id,expected_version:x.version};
    if (editing) {
      payload.content = text.value.trim();
      payload.paths = paths.value.split("\n").map(v=>v.trim()).filter(Boolean);
      if (!payload.content || payload.paths.length > 64 || /[\x00-\x1f\x7f]/.test(payload.content)) {
        warn(t("badInput"));
        return;
      }
    }
    report.hidden = true;
    detail.replaceChildren(summary,before);
    if (editing) {
      detail.append(node("h3","",t("newText")),node("div","preview value",payload.content),
        node("div","preview",payload.paths.join("\n") || t("noPaths")));
    } else if (action === "reverify") {
      detail.append(node("div","preview",x.paths.join("\n")),node("p","hint",t("verifyHint")));
    } else {
      detail.append(node("p","hint alert",t("withdrawHint")));
    }
    const key = {update:"confirmUpdate",reverify:"confirmReverify",retract:"confirmRetract"}[action];
    const send = button(t(key),null,submit,action === "retract" ? "danger" : "primary");
    const back = button(t("back"),null,edit);
    const actions = box("actions");
    if (editing) actions.append(back);
    actions.append(send);
    detail.append(field("reason",note),report,actions);
    async function submit() {
      if (id !== drawerVersion || !writable() || scope !== state.scope || send.disabled) return;
      send.disabled = back.disabled = note.disabled = true;
      send.textContent = t("busy");
      payload.reason = note.value.trim();
      try {
        const response = await fetch("/api/studio/decisions/"+action,{
          method:"POST",mode:"same-origin",cache:"no-store",credentials:"omit",redirect:"error",
          headers:{"Content-Type":"application/json","X-MemWeave-Studio-Token":access.csrf_token},
          body:JSON.stringify(payload)
        });
        const data = await response.json();
        if (id !== drawerVersion) return;
        if (!response.ok) {
          if (data.error === "stale_version") warn(t("conflict")+" · v"+data.current_version);
          else if (data.error === "confirmation_required") warn(t("confirmationRequired"));
          else if (data.error === "verification_disabled") warn(t("verificationDisabled"));
          else if (response.status === 400) warn(t("badInput"));
          else if (["working_changes","file_missing","invalid_anchor","unverified_anchor","git_unavailable"].includes(data.error)) warn(t("dirty"));
          else warn(t("writeError"));
          actions.replaceChildren(button(t("refresh"),"refresh",()=>{dismiss(); load(true);}));
          return;
        }
        dismiss();
        state.page = 0;
        toast("saved");
        await load(true);
      } catch {
        if (id === drawerVersion) warn(t("writeError"));
      }
    }
  }
  if (editing) edit();
  else preview();
}
function ledger(data) {
  const host = $("ledger");
  const opened = Boolean(host.querySelector("details[open]"));
  host.replaceChildren();
  if (!data?.present) return;
  if (!data.available) {
    host.append(node("p","hint alert",t(data.error==="live_project_only"?"syncLive":"syncInvalid")));
    return;
  }
  const fold = node("details","sync"+(data.in_sync?"":" pending"));
  fold.open = opened;
  const header = node("summary","",t(data.in_sync?"syncOK":"syncOpen"));
  const body = box("sync-content");
  for (const [key,count] of Object.entries(data.counts)) {
    if (key !== "in_sync" && count) header.append(badge(t(key)+" "+count,"warn"));
    body.append(box("row",badge(t(key)+" "+count),node("code","",data.slots[key].join(" · "))));
  }
  body.append(node("small","",t("excluded")+" "+data.excluded),node("p","",t("syncHint")));
  for (const cmd of ["memweave sync diff","memweave sync import --apply","memweave sync export --apply"]) {
    body.append(button(cmd,"copy",()=>copyPrompt(cmd,"syncCopied"),"link trace"));
  }
  fold.append(header,body);
  host.append(fold);
}
const kinds = {all:"kindAll",decisions:"kindDecisions",memories:"kindMemories",turns:"kindTurns"};
function showHits(data) {
  if (!state.q.trim()) {
    $("results").replaceChildren(node("div","empty",t(globalView() ? "crossHint" : "findStart")));
    return;
  }
  const term = state.q.trim().replace(/[.*+?^$(){}|[\]\\]/g,"\\$&");
  const split = new RegExp("("+term+")","ig");
  const hits = data.results.map(x => {
    const row = node("article","panel hit");
    const info = meta(x);
    info.prepend(badge(t(kinds[x.kind]),"info"));
    if (x.slot_key) info.append(node("code","",x.slot_key+" · v"+x.version));
    const snippet = node("div","body");
    x.snippet.split(split).forEach((part,i)=>{
      snippet.append(i%2 ? node("mark","",part) : document.createTextNode(part));
    });
    const actions = box("actions");
    const id = x.workspace_project_id;
    if (id) {
      info.prepend(badge(x.project_alias+" · "+id.slice(-8),"project-badge","workspace"));
      actions.append(button(t("source"),"timeline",()=>switchProject(id,x)));
    } else actions.append(trace(x.turn_id,true));
    if (x.kind === "decisions" && x.slot_id) {
      actions.append(button(t("chain"),"history",()=>id ? switchProject(id,x,true) : chain(x)));
    }
    row.append(info,snippet,actions);
    return row;
  });
  $("results").replaceChildren(...(hits.length ? hits : [empty()]));
}
function stats(counts) {
  const fields = {active_decisions:"decisions", NEEDS_REVERIFY:"NEEDS_REVERIFY", OK:"OK",
                  UNKNOWN:"UNKNOWN",turns:"timeline",audits:"history"};
  $("stats").replaceChildren(...Object.entries(fields).map(([key,image]) =>
    box("stat",label(node("span"),t(key),image),node("strong","",counts[key]))));
}
function showMemory(data, knowledge) {
  const panels = [];
  for (const key of ["memories","turns"]) {
    const el = panel(t(key === "turns" ? "messages" : "memories"),key === "turns" ? "timeline" : "archive");
    for (const x of data[key]) {
      const info = meta(x);
      info.prepend(badge(x.turn_id ? t(x.role)+" · #"+x.turn_seq : (x.slot_key || x.memory_type)+" · v"+x.version,"info"));
      el.append(box("record",info,node("div","body",x.content),trace(x.turn_id || x.source_turn_id)));
    }
    if (!data[key].length) el.append(node("p","",t("empty")));
    panels.push(el);
  }
  if (!state.time) {
    for (const key of ["entity_dossiers","session_scenes"]) {
      const el = panel(t(key),key === "entity_dossiers" ? "doctor" : "history");
      for (const x of knowledge[key]) {
        const points = x.summary.profile_points || x.summary.points || [];
        const text = Array.isArray(points) && points.length ? points.map(p=>p.text || JSON.stringify(p)).join("\n") : JSON.stringify(x.summary,null,2);
        el.append(box("record", node("h3","",x.entity_name || x.title),node("div","body",text),
          box("traces", ...x.source_turn_ids.map(uid=>trace(uid)))));
      }
      if (!knowledge[key].length) el.append(node("p","", t(knowledge.available[key] ? "noKnowledge" : "missing")));
      panels.push(el);
    }
  }
  $("results").replaceChildren(box("columns", ...panels));
}
function privacy(d) {
  const config = panel(t("config"),"lock");
  for (const k of ["mode","preset"]) config.append(box("row record",t(k),
    node("strong","",d[k] || "BM25"),badge(t(d[k+"_source"]))));
  const models = panel(t("models"),"archive");
  for (const [key,ready] of Object.entries(d.models)) models.append(box("row record",
    key === "e5" ? "multilingual-e5-small" : "BGE-M3",badge(t(ready?"ready":"absent"),ready?"good":"")));
  const egress = panel(t("egress"),"doctor");
  egress.append(node("p","",t("scopeNotice")));
  for (const key of d.data_egress.modules) egress.append(box("row record",badge(key,"info"),t(key)));
  if (!d.data_egress.modules.length) egress.append(node("p","hint",t(d.data_egress.offline_only ? "offline" : "invalid")));
  const audit = panel(t("export"),"download");
  audit.append(node("p","",t("exportHint")),node("p","hint",state.time ? t("past")+" · "+date(state.time) : t("now")));
  const links = box("actions");
  for (const format of ["markdown","json"]) {
    const a = label(node("a","download"+(format==="markdown" ? " primary":"")),t("download")+" "+(format==="markdown"?"Markdown":"JSON"),"download");
    a.href = api("export",{format,as_of:state.time});
    a.download = "memweave-audit." + (format === "markdown" ? "md" : "json");
    links.append(a);
  }
  audit.append(links);
  $("results").replaceChildren(box("columns",box("stack",config,models),box("stack",egress,audit)));
}


async function switchProject(id,hit,history=false) {
  reset();
  state.project = id;
  state.tab = id ? "decisions" : "workspace";
  state.scope = hit?.scope || "";
  state.auto = false;
  state.selection = null;
  state.fingerprint = state.database = "";
  $("task").replaceChildren();
  $("task").title = $("scopeName").textContent = $("database").textContent = "";
  chrome();
  const expected = generation + 1;
  await load(true);
  if (hit && generation === expected && state.selection && !$("notice").classList.contains("error")) {
    if (history) await chain(hit);
    else await source(hit.turn_id);
  }
}
function projectOptions() {
  const picker = $("project");
  picker.replaceChildren(option("",t("allProjects")));
  for (const p of state.projects) {
    const labels = [p.alias,p.project_id.slice(-8)];
    if (p.status !== "ready") labels.push(t(p.status));
    if (p.stale_decisions) labels.push(t("stale_decisions")+" "+p.stale_decisions);
    if (p.sync_drift) labels.push(t("drift")+" "+p.sync_drift);
    const item = option(p.project_id,labels.join(" · "));
    item.disabled = p.status !== "ready";
    picker.append(item);
  }
  picker.value = state.project;
}
function dashboard(data) {
  const metrics = {project_count:"workspace",healthy_count:"OK",active_decisions:"decisions",
    stale_decisions:"NEEDS_REVERIFY",drift_projects:"git"};
  $("stats").replaceChildren(...Object.entries(metrics).map(([key,image])=>
    box(data[key] && ["stale_decisions","drift_projects"].includes(key) ? "stat attention" : "stat",
      label(node("span"),t(key),image),node("strong","",data[key]))));
  const grid = box("project-grid");
  for (const p of data.projects) {
    const live = p.status === "ready";
    const card = node("article","panel project-card");
    card.dataset.status = p.status;
    const heading = box("",node("h2","",p.alias),node("code","",p.project_id.slice(-8)+" · "+p.mode));
    const tag = badge(t(live ? "healthy_count" : p.status),"project-state "+(live ? "good" : "warn"));
    const numbers = box("project-metrics");
    for (const [key,n] of [["active_decisions",p.active_decisions],
                            ["stale_decisions",p.verify_available ? p.stale_decisions : null],["drift",p.sync_drift]]) {
      numbers.append(box(n && key !== "active_decisions" ? "attention" : "",
        node("strong","",live ? n ?? "—" : "—"),t(key)));
    }
    const open = button(t("openProject"),"go",()=>switchProject(p.project_id));
    open.disabled = !live;
    card.append(box("row",heading,tag),numbers,
      node("small","",(p.registered ? "" : t("unregistered")+" · ")+t("turns")+" "+p.turns_count+" · "+date(p.last_activity_at)),open);
    grid.append(card);
  }
  $("results").replaceChildren(box("workspace-help",icon("lock"),t("verifyHintShort"),
    node("code","","memweave studio --project <dir> --allow-write")),grid);
}
async function loadWorkspace(discover,current) {
  if (discover) {
    const data = await read("workspace/overview");
    if (current !== generation) return;
    state.projects = data.projects;
    projectOptions();
    $("database").textContent = "SQLite · "+t("allProjects");
    label($("state"),data.healthy_count+" / "+data.project_count+" "+t("healthy_count"),"workspace");
    if (state.tab === "workspace") dashboard(data);
    else filters({});
  }
  $("notice").textContent = "";
  if (state.tab === "search") {
    const page = state.q.trim() ? await read("workspace/search",{q:state.q.trim(),kind:state.kind,limit:pageSize}) : {};
    if (current !== generation) return;
    showHits(page);
    const notes = [];
    if (page.unavailable) notes.push(t("skippedProjects")+" "+page.unavailable);
    if (page.more) notes.push(t("crossMore"));
    $("notice").textContent = notes.join(" · ");
  }
}
function reset() {
  state.page = 0;
  state.q = state.time = state.session = "";
  state.status = "ALL";
  state.kind = "all";
  dismiss();
}
function chrome() {
  const en = state.language === "en";
  $("workspacePicker").hidden = access.mode !== "workspace";
  $("allProjects").hidden = !state.project;
  $("task").closest("label").hidden = $("scopeName").hidden = $("auto").hidden = globalView();
  $("stats").classList.toggle("workspace-stats",globalView());
  if (access.mode === "workspace") {
    label($("allProjects"),t("allProjects"),"workspace");
    projectOptions();
  }
  document.documentElement.lang = en ? "en" : "zh-CN";
  document.querySelectorAll("[data-label]").forEach(el => {el.textContent = t(el.dataset.label);});
  label($("readonly"), t(access.allow_write?"writeMode":"readonly"), access.allow_write?"NEEDS_REVERIFY":"lock");
  $("readonly").className = "badge " + (access.allow_write ? "enabled" : "safe");
  label($("reload"),t("refresh"),"refresh");
  label($("close"),t("close"),"close");
  $("lang").textContent = en ? "中文" : "EN";
  $("lang").setAttribute("aria-label",t("lang"));
  $("auto").title = t("autoHint");
  $("auto").textContent = t("auto");
  $("auto").setAttribute("aria-checked",String(state.auto));
  $("tabs").setAttribute("aria-label", t("tabs"));
  const tabs = globalView() ? ["workspace","search"] : ["decisions","timeline","doctor","search"];
  const name = tab => globalView() && tab === "search" ? "cross" : tab;
  $("tabs").replaceChildren(...tabs.map(tab=>{
    const el = button(t(name(tab)),tab,()=>{
      if (tab === state.tab) return;
      const previousTime = state.time;
      reset();
      state.time = previousTime;
      state.tab = tab;
      chrome();
      load(true);
    });
    if (tab===state.tab) el.setAttribute("aria-current","page");
    return el;
  }));
  const stem = state.tab === "decisions" ? "decision" : name(state.tab);
  $("title").textContent = t(stem+"Title");
  $("subtitle").textContent = t(stem+"Intro");
}
function filters(data) {
  const controls = $("controls");
  controls.replaceChildren();
  if (state.tab === "doctor") return;
  const bar = box("bar");
  const input = node("input");
  input.type = "search";
  input.id = "search";
  input.maxLength = 256;
  input.value = state.q;
  input.placeholder = t(state.tab === "decisions" ? "slotHint" : state.tab === "search" ? "findText" : "messageHint");
  if (globalView()) input.placeholder = t("crossHint");
  input.setAttribute("aria-label",input.placeholder);
  input.addEventListener("input",()=>{
    state.q = input.value;
    state.page = 0;
    clearTimeout(debounce);
    debounce = setTimeout(()=>load(false),250);
  });
  if (state.tab === "decisions") {
    const group = box("filters");
    for (const k of ["ALL","NEEDS_REVERIFY","OK","UNKNOWN"]) {
      const b = button(t(k),null,()=>{
        state.status = k;
        state.page = 0;
        for (const chip of group.children) chip.setAttribute("aria-pressed",String(chip===b));
        load(false);
      });
      b.setAttribute("aria-pressed",String(k===state.status));
      group.append(b);
    }
    bar.append(group);
  } else if (state.tab === "search") {
    bar.classList.add("global-search");
    const group = box("filters");
    for (const [k,key] of Object.entries(kinds)) {
      const b = button(t(key),null,()=>{
        state.kind = k;
        state.page = 0;
        for (const chip of group.children) chip.setAttribute("aria-pressed",String(chip===b));
        load(false);
      });
      b.dataset.kind = k;
      b.setAttribute("aria-pressed",String(k===state.kind));
      group.append(b);
    }
    bar.append(group);
  }
  if (!globalView() && (state.tab !== "decisions" || state.time)) {
    const times = [option("",t("now")), ...data.timestamps.map(v=>option(v,date(v)+" · "+v.slice(20,26)))];
    const time = select(t("asOf"),times,state.time,v=>{
      state.time = v;
      state.session = "";
      state.page = 0;
      load(true);
    });
    time.id = "asOf";
    controls.append(box("snapshot", icon("history"),node("strong","",t("asOf")), time));
  }
  if (state.tab === "timeline") {
    const sessions = [option("",t("sessions")), ...data.sessions.map(v=>option(v,v))];
    bar.append(select(t("session"),sessions,state.session,v=>{
      state.session=v;
      state.page=0;
      load(false);
    }));
  }
  bar.append(box("search", icon("search"), input));
  controls.append(bar);
}
function pages(more) {
  const page = $("pager");
  page.replaceChildren();
  if (!state.page && !more) return;
  for (const step of [-1,1]) {
    const b = button(t(step<0?"previous":"next"),null,()=>{
      state.page += step;
      load(false);
      $("title").scrollIntoView({block:"start"});
    });
    b.disabled = step<0 ? state.page===0 : !more;
    page.append(b);
    if (step<0) page.append(String(state.page+1));
  }
}
async function load(discover, silent=false) {
  const current = ++generation;
  clearTimeout(debounce);
  state.loading=true;
  $("results").setAttribute("aria-busy","true");
  if (!silent) {
    $("results").replaceChildren();
    $("pager").replaceChildren();
    $("notice").className="";
    $("notice").textContent=t("loading");
    if (discover) {
      $("stats").replaceChildren();
      $("ledger").replaceChildren();
      $("state").textContent="";
      $("controls").replaceChildren();
    }
  }
  try {
    if (globalView()) {
      await loadWorkspace(discover,current);
      return;
    }
    if (discover) {
      const data = await read("scopes",{as_of:state.time});
      if (current !== generation) return;
      state.scope = data.scope || "";
      state.selection = data;
      const task = $("task");
      const full = s => [s.task_id,s.project_id,s.user_id,s.tenant_id].join(" · ");
      task.replaceChildren(...data.scopes.map(s=>{
        const name = s.task_id.length > 24 ? s.task_id.slice(0,12)+"…"+s.task_id.slice(-10) : s.task_id;
        const el = option(s.id,name+" · "+s.project_id+" · "+s.user_id+" · "+s.tenant_id);
        el.title = full(s);
        return el;
      }));
      if (!data.scopes.length) task.append(option("",t("noScope")));
      task.value=state.scope;
      task.title = task.selectedOptions[0]?.title || t("noScope");
      $("scopeName").textContent = task.title;
      task.disabled=!data.scopes.length;
      filters(data);
    }
    const fields = {offset:state.page*pageSize,limit:pageSize};
    const tasks = [];
    if (discover) tasks.push(read("overview",{as_of:state.time}));
    if (state.tab==="decisions") tasks.push(read("decisions",{...fields,status:state.status,q:state.q,as_of:state.time}),
      read("sync-diff",{as_of:state.time}).catch(()=>null));
    if (state.tab==="search") tasks.push(state.q.trim() ?
      read("search",{...fields,kind:state.kind,q:state.q.trim(),as_of:state.time}) : {results:[]});
    if (state.tab==="timeline") tasks.push(read("timeline",{...fields,session_id:state.session,as_of:state.time,q:state.q}),
      read("knowledge",{...fields,as_of:state.time}));
    if (state.tab==="doctor") tasks.push(read("doctor"));
    const items = await Promise.all(tasks);
    if (current !== generation) return;
    if (discover) {
      const overview=items.shift();
      state.fingerprint=overview.fingerprint;
      state.database=overview.database;
      $("database").textContent="SQLite · "+overview.database+" · v"+overview.version;
      if (state.tab==="decisions") stats(overview.counts);
      else $("stats").replaceChildren();
      const live=state.time ? "past" : state.tab==="decisions" ? (overview.git_enabled ? "gitOn":"gitOff") : "now";
      label($("state"),t(live),state.tab==="decisions" ? "git" : "history");
    }
    const [data,knowledge]=items;
    $("notice").className="";
    $("notice").textContent=state.time ? t("replayNote") :
      writable() && !access.git_verify_enabled && state.tab==="decisions" ? t("verificationDisabled") :
        (state.selection && Object.values(state.selection.available).includes(false) ? t("missing") : "");
    if (state.tab==="decisions") {
      ledger(knowledge);
      $("results").replaceChildren(...(data.decisions.length ? data.decisions.map(decision) : [empty()]));
    } else if (state.tab==="timeline") showMemory(data,knowledge);
    else if (state.tab==="search") showHits(data);
    else privacy(data);
    pages(data.more || knowledge?.more);
  } catch {
    if (current !== generation) return;
    $("results").replaceChildren();
    $("notice").className="error";
    $("notice").textContent=t("unavailable");
  } finally {
    if (current===generation) {
      state.loading=false;
      $("results").setAttribute("aria-busy","false");
    }
  }
}
$("project").addEventListener("change",()=>switchProject($("project").value));
$("allProjects").addEventListener("click",()=>switchProject(""));
$("task").addEventListener("change",()=>{
  reset();
  state.scope=$("task").value;
  load(true);
});
$("reload").addEventListener("click",()=>{ dismiss(); load(true); });
$("lang").addEventListener("click",()=>{
  dismiss();
  state.language=state.language==="en"?"zh":"en";
  chrome();
  load(true);
});
$("auto").addEventListener("click",()=>{
  state.auto=!state.auto;
  $("auto").setAttribute("aria-checked",String(state.auto));
});
$("close").addEventListener("click",dismiss);
$("drawer").addEventListener("cancel",dismiss);
let polling = false;
setInterval(async()=>{
  if (polling || !state.auto || state.loading || state.time || document.hidden ||
      $("drawer").open || document.activeElement?.id==="search") return;
  const current=generation;
  polling=true;
  try {
    const probe=await read("overview",{fingerprint:1});
    if (state.auto && current===generation && probe.fingerprint!==state.fingerprint) await load(true,true);
  } catch {
    if (current===generation) $("notice").textContent=t("unavailable");
  } finally { polling=false; }
},3000);
async function start() {
  try {
    access = await read("session");
    if (globalView()) state.tab = "workspace";
  } catch {
    access = {allow_write:false};
  }
  chrome();
  await load(true);
}
start();
