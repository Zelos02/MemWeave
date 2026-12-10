const STRATEGIES = {
  memweave: "MemWeave",
  recent_truncate: "Recent-Truncate",
};
const DEFAULT_VARIANTS = ["Recent-Truncate", "Naive-RAG", "Full-Context", "MemWeave"];
const METRICS = [
  { key: "answer_accuracy", label: "综合准确率 / 通过率", ratio: true },
  { key: "coreference_accuracy", label: "多轮指代 / 跨会话", ratio: true },
  { key: "condition_sync_accuracy", label: "条件变更同步", ratio: true },
  { key: "conflict_l1_recall", label: "L1 冲突/缺口检出", ratio: true },
  { key: "conflict_l2_recall", label: "L2 隐性语义冲突", ratio: true },
  { key: "current_mode_recall_at_5", label: "当前 Recall@5", ratio: true },
  { key: "injection_hit_rate", label: "注入命中率", ratio: true },
  { key: "obsolete_leak_rate", label: "旧值泄漏率（越低越好）", ratio: true },
  { key: "foreground_tokens", label: "均题前台 Tokens", unit: "tokens" },
  { key: "ttft_p95_ms", label: "TTFT P95", unit: "ms" },
  { key: "end_to_end_tokens", label: "端到端 Tokens", unit: "tokens" },
  { key: "history_tool_assisted_recall", label: "历史工具辅助召回", ratio: true },
  { key: "weighted_cost", label: "加权成本" },
  { key: "background_tokens", label: "后台 Tokens", unit: "tokens" },
];
const LAYERS = { L0: "核心", L1: "近期", L2: "摘要", L3: "归档" };
const SUMMARY_GROUPS = {
  goal_and_constraints: "目标与约束",
  confirmed_facts: "已确认事实",
  completed_and_open_items: "已完成与未完成事项",
  recent_changes: "近期变更",
};
const number = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });
const reportDate = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" });

export function providerUsageLabel(usage) {
  return `厂商实计 输入 ${number.format(usage.prompt_tokens)} / 输出 ${number.format(usage.output_tokens)} / 合计 ${number.format(usage.total_tokens)} tokens`;
}

function metricValue(value, metric, showUnit = false) {
  if (!Number.isFinite(value)) return "—";
  if (metric.ratio) return percent.format(value);
  return number.format(value) + (showUnit && metric.unit ? ` ${metric.unit}` : "");
}

export function createDashboard({ byId, node, request, sourceButton, onOpen }) {
  const auditTab = byId("audit-tab");
  const dashboardTab = byId("dashboard-tab");
  const tabs = [auditTab, dashboardTab];
  const metricSelect = byId("benchmark-metric");
  const reportSelect = byId("benchmark-report");
  const refresh = byId("refresh-benchmark");
  const status = byId("benchmark-status");
  const benchmark = byId("benchmark-data");
  let report = null;
  let reportRequest = 0;

  function selectTab(tab) {
    for (const item of tabs) {
      const selected = item === tab;
      item.setAttribute("aria-selected", String(selected));
      item.tabIndex = selected ? 0 : -1;
      byId(item.getAttribute("aria-controls")).hidden = !selected;
    }
    if (tab === dashboardTab) {
      void loadReport();
      onOpen();
    }
  }

  function renderUsage(telemetry) {
    const target = byId("compression-usage");
    const strategy = byId("round-strategy");
    target.replaceChildren();
    if (!telemetry) {
      strategy.hidden = true;
      target.append(node("p", "empty-note", "发送消息后查看 L0–L3 的预算用量和裁剪记录。"));
      return;
    }
    strategy.textContent = STRATEGIES[telemetry.strategy] ?? STRATEGIES.memweave;
    strategy.hidden = false;

    const layers = Object.keys(LAYERS).map((layer) => [layer, telemetry.layers?.[layer] ?? 0]);
    const total = layers.reduce((sum, [, value]) => sum + value, 0);
    const promptTok = telemetry.usage?.prompt_tokens ?? 0;
    const totalTok = telemetry.usage?.total_tokens ?? promptTok;
    const historyBudget = Math.max(0, telemetry.history_budget ?? 0);
    const totalLine = node("div", "budget-total");
    const headline = total > 0
      ? `历史分层 ${number.format(total)} tok（本轮合计 ${number.format(totalTok)} tok）`
      : `本轮总计 ${number.format(totalTok)} tok（历史分层 0）`;
    totalLine.append(node("strong", null, headline),
      node("span", null, `历史可用 ${number.format(historyBudget)}`));
    const budgetStrip = node("div", "layer-strip");
    budgetStrip.setAttribute("aria-hidden", "true");
    const layerUsage = node("dl", "layer-list");
    for (const [layer, used] of layers) {
      const area = node("span");
      area.dataset.layer = layer;
      area.style.flexBasis = `${100 * used / (Math.max(total, historyBudget) || 1)}%`;
      budgetStrip.append(area);
      const item = node("div", "layer-item");
      item.dataset.layer = layer;
      const count = node("dd", null, number.format(used));
      const quota = telemetry.quotas?.[layer];
      if (Number.isFinite(quota)) {
        const baseline = node("span", null, ` / ${number.format(quota)}`);
        baseline.title = "基准配额";
        count.append(baseline);
      }
      item.append(node("dt", null, `${layer} ${LAYERS[layer]}`), count);
      layerUsage.append(item);
    }
    target.append(totalLine, budgetStrip, layerUsage);
    if (telemetry.provider_usage) {
      target.append(node("p", "provider-usage", providerUsageLabel(telemetry.provider_usage)));
    }
    const truncated = telemetry.truncated_turn_ids ?? [];
    const cleared = telemetry.cleared_tool_results ?? [];
    const counts = node("div", "reduction-counts");
    for (const [name, total] of [["工具结果清理", cleared.length], ["超长轮次截断", truncated.length]]) {
      const item = node("span", null, `${name} `);
      item.append(node("strong", null, `${number.format(total)} 条`));
      counts.append(item);
    }
    target.append(counts);
    if (telemetry.summary_version != null && telemetry.layers?.L2 > 0) {
      const coverage = telemetry.covered_until_turn_seq;
      const coverageLabel = coverage != null ? `，覆盖至第 ${coverage} 轮` : "";
      target.append(node("p", "empty-note", `本轮采用 L2 摘要 v${telemetry.summary_version}${coverageLabel}。`));
    }
    if (truncated.length || cleared.length) {
      const detail = node("details", "compression-details");
      const list = node("ul");
      for (const item of cleared) {
        const row = node("li", null, `${item.tool_name ?? "工具结果"} / ${number.format(item.token_count ?? 0)} tokens`);
        if (item.result_id) {
          const saved = node("button", "text-button", "查看完整结果");
          saved.type = "button";
          saved.dataset.toolResultId = item.result_id;
          row.append(saved);
        }
        if (item.source_turn_id) row.append(sourceButton(item.source_turn_id, "查看来源原话", item.source_turn_seq));
        list.append(row);
      }
      for (const turnId of truncated) {
        const row = node("li", null, "超长轮次");
        row.append(sourceButton(turnId, `查看原话 ${turnId.slice(0, 8)}`));
        list.append(row);
      }
      detail.append(node("summary", null, "查看清理与截断来源"), list);
      target.append(detail);
    }
    for (const warning of telemetry.budget_warnings ?? []) target.append(node("p", "budget-warning", warning));
  }

  function renderSummary(summary, fallback = "长对话产生摘要后，可在此查看覆盖轮次和来源。") {
    const target = byId("compression-summary");
    target.replaceChildren();
    if (!summary) {
      target.append(node("p", "empty-note", fallback));
      return;
    }
    target.append(node("p", "summary-coverage", `v${summary.version} / 覆盖至第 ${summary.covered_until_turn_seq} 轮`));
    const groups = node("div", "summary-scroll");
    groups.tabIndex = 0;
    groups.setAttribute("role", "region");
    groups.setAttribute("aria-label", "滚动摘要条目");
    for (const [key, title] of Object.entries(SUMMARY_GROUPS)) {
      const items = summary.summary_json?.[key] ?? [];
      if (!items.length) continue;
      const group = node("section", "summary-group");
      const list = node("ul", "summary-items");
      for (const item of items) {
        const row = node("li", "summary-item", item.text);
        if (item.source_turn_id) row.append(sourceButton(item.source_turn_id, "查看原话", item.source_turn_seq));
        list.append(row);
      }
      group.append(node("h4", null, title), list);
      groups.append(group);
    }
    target.append(groups.childElementCount ? groups : node("p", "empty-note", "覆盖区间内暂无可展示的摘要条目。"));
  }

  function reportVariants(data = report) {
    if (Array.isArray(data?.variants) && data.variants.length) return data.variants;
    return DEFAULT_VARIANTS.filter((name) => Object.hasOwn(data?.summary ?? {}, name));
  }

  function renderBars() {
    const target = byId("benchmark-chart");
    const metric = METRICS.find(({ key }) => key === metricSelect.value);
    target.replaceChildren();
    if (!metric || !report) return;
    const variants = reportVariants(report);
    const values = variants.map((name) => report.summary[name]?.[metric.key]);
    const max = metric.ratio ? 1 : Math.max(0, ...values.filter(Number.isFinite));
    const list = node("ul", "benchmark-bars");
    for (const [index, name] of variants.entries()) {
      const value = values[index];
      const row = node("li", "benchmark-bar");
      const heading = node("div", "benchmark-bar-header");
      heading.append(node("span", null, name), node("span", "benchmark-bar-value", metricValue(value, metric, true)));
      const track = node("div", "benchmark-track");
      track.setAttribute("aria-hidden", "true");
      const bar = node("span");
      bar.dataset.variant = name.toLowerCase().startsWith("memweave") ? "memweave" : name.toLowerCase();
      bar.style.width = Number.isFinite(value) && max > 0 ? `${Math.min(1, Math.max(0, value / max)) * 100}%` : "0%";
      track.append(bar);
      row.append(heading, track);
      list.append(row);
    }
    target.append(list);
  }

  function renderTable(metrics) {
    const target = byId("benchmark-table");
    const variants = reportVariants(report);
    const scroll = node("div", "benchmark-table-wrap");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "策略实测数据表");
    const table = node("table", "benchmark-table");
    const head = node("thead");
    const heading = node("tr");
    for (const label of ["策略", ...metrics.map(({ label, unit }) => unit === "ms" ? `${label} (ms)` : label)]) {
      const item = node("th", null, label);
      item.scope = "col";
      heading.append(item);
    }
    head.append(heading);
    const body = node("tbody");
    for (const name of variants) {
      const row = node("tr");
      const strategy = node("th", null, name);
      strategy.scope = "row";
      row.append(strategy, ...metrics.map((metric) => node("td", null, metricValue(report.summary[name]?.[metric.key], metric))));
      body.append(row);
    }
    table.append(head, body);
    scroll.append(table);
    target.replaceChildren(scroll);
  }

  async function loadReport() {
    const current = ++reportRequest;
    refresh.disabled = true;
    status.textContent = "正在读取最新评测报告…";
    try {
      const data = await request(`/api/v1/eval/latest?report=${encodeURIComponent(reportSelect.value)}`);
      if (current !== reportRequest) return;
      const variants = reportVariants(data);
      if (!variants.length) {
        throw new Error("报告缺少策略对比结果。");
      }
      const metrics = METRICS.filter(({ key }) => variants.some((name) => Number.isFinite(data.summary[name]?.[key])));
      if (!metrics.length) throw new Error("报告里暂无可展示的实测值。");
      report = data;
      const metadata = [];
      if (data.title) metadata.push(data.title);
      else if (data.phase === "phase4") metadata.push("Phase 4 公开基准格式");
      const date = new Date(data.generated_at);
      if (!Number.isNaN(date.getTime())) metadata.push(reportDate.format(date));
      if (Number.isFinite(data.setup_round_count)) metadata.push(`${data.setup_round_count} 轮历史`);
      if (Number.isFinite(data.query_count)) metadata.push(`${data.query_count} 个查询`);
      if (data.token_unit) metadata.push(data.token_unit === "offline UTF-8 token estimate" ? "离线 UTF-8 Token 估算" : data.token_unit);
      const weights = data.cost_weights;
      if (Number.isFinite(weights?.foreground) && Number.isFinite(weights?.background)) {
        metadata.push(`成本权重 前台 ${weights.foreground} / 后台 ${weights.background}`);
      }
      status.textContent = metadata.join("　/　");
      const preferred = data.default_metric || metrics[0].key;
      metricSelect.replaceChildren(...metrics.map(({ label, key }) => new Option(label, key)));
      metricSelect.value = metrics.some(({ key }) => key === preferred) ? preferred : metrics[0].key;
      renderBars();
      renderTable(metrics);
      benchmark.hidden = false;
    } catch (error) {
      if (current !== reportRequest) return;
      report = null;
      benchmark.hidden = true;
      status.textContent = error.status === 404
        ? "尚无本地评测报告。生成报告后，再刷新此视图。"
        : `无法读取评测报告。${error.message}`;
    } finally {
      if (current === reportRequest) refresh.disabled = false;
    }
  }

  for (const tab of tabs) {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (event) => {
      let selected;
      if (event.key === "Home") selected = tabs[0];
      if (event.key === "End") selected = tabs.at(-1);
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") selected = tabs.find((item) => item !== tab);
      if (!selected) return;
      event.preventDefault();
      selectTab(selected);
      selected.focus();
    });
  }
  metricSelect.addEventListener("change", renderBars);
  reportSelect.addEventListener("change", loadReport);
  refresh.addEventListener("click", loadReport);
  return { renderUsage, renderSummary, show: () => selectTab(dashboardTab) };
}
