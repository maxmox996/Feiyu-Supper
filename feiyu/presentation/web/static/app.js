const element = (id) => document.getElementById(id);
const sources = { onebot: "OneBot", model: "模型", system: "系统" };
const levels = { info: "信息", warning: "警告", error: "错误" };

let snapshot = null;
let polling = null;
let refreshing = false;
let savedSettings = null;
let authEpoch = 0;

async function api(path, { method = "GET", body } = {}) {
  const headers = method === "GET" ? {} : { "X-Feiyu-Request": "1" };
  const options = { method, headers, cache: "no-store" };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(result.detail || "请求失败，请稍后重试");
    error.status = response.status;
    throw error;
  }
  return result;
}

function feedback(id, message = "", error = false) {
  const output = element(id);
  output.textContent = message;
  output.hidden = !message;
  output.dataset.error = error;
}

function showLogin(focus = false) {
  authEpoch += 1;
  element("plugin-list").replaceChildren();
  feedback("plugin-feedback");
  selectedRunId = null;
  runsSnapshot = [];
  backgroundJobsSnapshot = [];
  backgroundJobActions.clear();
  element("background-job-list").replaceChildren();
  element("background-jobs-count").textContent = "—";
  element("empty-background-jobs").hidden = false;
  element("empty-background-jobs").textContent = "登录后读取后台任务。";
  feedback("background-jobs-feedback");
  element("run-list").replaceChildren();
  element("run-detail-content").replaceChildren();
  element("run-detail-panel").hidden = true;
  renderRunStats();
  feedback("runs-feedback");
  clearInterval(polling);
  polling = null;
  snapshot = null;
  savedSettings = null;
  element("shell").hidden = true;
  element("auth").hidden = false;
  element("login-form").reset();
  element("settings-form").reset();
  element("trial-form").reset();
  element("trial-result").hidden = true;
  element("trial-empty").hidden = false;
  for (const id of ["trial-question", "trial-reply", "trial-meta"]) element(id).textContent = "";
  for (const id of ["sync-feedback", "save-feedback", "trial-feedback", "copy-feedback"]) feedback(id);
  if (focus) element("login-token").focus();
}

function showDashboard() {
  element("auth").hidden = true;
  element("shell").hidden = false;
  if (!polling) polling = setInterval(() => {
    if (!document.hidden) refresh();
  }, 4000);
}

function setStep(name, label, detail, state = "") {
  element(`${name}-state`).textContent = label;
  element(`${name}-detail`).textContent = detail;
  element(`${name}-dot`).dataset.state = state;
}

function renderStatus(data) {
  const { connection, settings, trial } = data;
  const hasModel = Boolean(settings.model_base_url && settings.model_name);
  const ready = connection.connected && hasModel;
  element("service-state").textContent = "服务运行中";
  element("service-dot").dataset.state = "good";
  element("summary").textContent = ready
    ? "QQ 已接入，模型已配置。可在 QQ 验证回复。"
    : connection.connected
      ? "QQ 已接入。保存模型配置后即可验证 AI 回复。"
      : "等待 NapCat 接入。配置完成后可在 QQ 私聊发送 /ping。";

  const qqDetail = connection.bot_id ? `机器人 QQ ${connection.bot_id}` : "反向 WebSocket";
  setStep("qq", connection.connected ? "已连接" : "未连接", qqDetail, connection.connected ? "good" : "");
  if (trial?.ok) setStep("model", "试聊通过", `${trial.elapsed_ms} ms · ${settings.model_name}`, "good");
  else if (trial) setStep("model", "试聊失败", trial.detail, "bad");
  else setStep("model", hasModel ? "待试聊" : "待配置", settings.model_name || "Chat Completions", "");

  const delivery = connection.last_delivery;
  if (delivery?.ok) {
    const at = new Date(delivery.at * 1000);
    setStep("reply", "已确认", `最近发送 ${at.toLocaleTimeString("zh-CN", { hour12: false })}`, "good");
  } else if (delivery) {
    setStep("reply", "发送失败", delivery.detail, "bad");
  } else {
    setStep("reply", "待验证", "等待发送回执");
  }
  element("key-state").textContent = data.model_key_set ? "API Key 已通过环境变量设置" : "API Key 未设置";
  element("trial-send").disabled = !hasModel || element("trial-form").dataset.busy === "true";
  element("version").textContent = `v${data.version}`;
  element("version").hidden = false;
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  element("ws-url").textContent = `${protocol}//${location.host}${data.ws_path}`;
  element("connect-hint").hidden = settings.private_enabled === false;
}

function renderSettings(settings) {
  element("model-base").value = settings.model_base_url;
  element("model-name").value = settings.model_name;
  element("system-prompt").value = settings.system_prompt;
  element("groups").value = settings.group_ids.join(", ");
  element("history-turns").value = settings.history_turns;
  element("pet-enabled").checked = settings.pet_enabled;
  element("private-enabled").checked = settings.private_enabled;
  savedSettings = settings;
}

function renderLogs() {
  if (!snapshot) return;
  const selected = element("activity-filter").value;
  const events = snapshot.events.filter((event) => !selected || event.level === selected);
  const rows = events.map((event) => {
    const row = document.createElement("tr");
    const at = new Date(event.at);
    const time = document.createElement("time");
    time.dateTime = event.at;
    time.textContent = at.toLocaleString("zh-CN", {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
      hour12: false,
    });
    row.insertCell().append(time);
    row.insertCell().textContent = sources[event.source] || event.source;
    const level = row.insertCell();
    level.className = "level";
    level.dataset.level = event.level;
    level.textContent = levels[event.level] || event.level;
    row.insertCell().textContent = event.detail;
    return row;
  });
  element("events").replaceChildren(...rows);
  element("empty-log").hidden = Boolean(rows.length);
  element("empty-log").textContent = selected ? "暂无此级别的日志。" : "暂无运行日志。";
}

async function refresh({ authenticate = false } = {}) {
  if (refreshing) return;
  refreshing = true;
  const epoch = authEpoch;
  element("refresh").disabled = true;
  try {
    const data = await api("/api/overview");
    if (epoch !== authEpoch) return;
    snapshot = data;
    if (!savedSettings) renderSettings(snapshot.settings);
    renderStatus(snapshot);
    renderLogs();
    feedback("sync-feedback");
    if (!polling) loadPlugins();
    showDashboard();
    refreshRuns();
  } catch (error) {
    if (epoch !== authEpoch) return;
    if (error.status === 401) {
      if (authenticate) showLogin();
      else {
        showLogin(true);
        feedback("login-feedback", "登录已过期，请重新登录。");
      }
    } else if (authenticate) {
      feedback("login-feedback", "暂时无法连接服务，请刷新后重试。", true);
    } else {
      element("service-state").textContent = "状态读取失败";
      element("service-dot").dataset.state = "bad";
      feedback("sync-feedback", "暂时无法刷新状态，请重试。", true);
    }
  } finally {
    refreshing = false;
    element("refresh").disabled = false;
  }
}

element("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  feedback("login-feedback");
  try {
    await api("/api/login", { method: "POST", body: { token: element("login-token").value } });
    element("login-token").value = "";
    await refresh({ authenticate: true });
    if (!element("shell").hidden) {
      element("overview-title").tabIndex = -1;
      element("overview-title").focus({ preventScroll: true });
    }
  } catch (error) {
    feedback("login-feedback", error.message, true);
  } finally {
    button.disabled = false;
  }
});

element("logout").addEventListener("click", async () => {
  try {
    await api("/api/logout", { method: "POST" });
    showLogin(true);
  } catch {
    feedback("sync-feedback", "退出失败，请重试。", true);
  }
});

element("refresh").addEventListener("click", () => refresh());
element("refresh-runs").addEventListener("click", refreshRuns);
element("refresh-background-jobs").addEventListener("click", refreshBackgroundJobs);
element("activity-filter").addEventListener("change", renderLogs);
element("copy-url").addEventListener("click", async () => {
  if (!snapshot) return;
  try {
    await navigator.clipboard.writeText(element("ws-url").textContent);
    feedback("copy-feedback", "已复制。");
  } catch {
    const range = document.createRange();
    range.selectNodeContents(element("ws-url"));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    feedback("copy-feedback", "已选中地址，请手动复制。");
  }
});

element("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  const groups = element("groups").value.split(/[\s,，、]+/).filter(Boolean);
  const body = {
    model_base_url: element("model-base").value,
    model_name: element("model-name").value,
    system_prompt: element("system-prompt").value,
    group_ids: [...new Set(groups)],
    history_turns: element("history-turns").valueAsNumber,
    pet_enabled: element("pet-enabled").checked,
    private_enabled: element("private-enabled").checked,
  };
  try {
    const settings = await api("/api/settings", { method: "PUT", body });
    renderSettings(settings);
    feedback("save-feedback", "配置已保存。");
    await refresh();
  } catch (error) {
    feedback("save-feedback", error.message, true);
    if (error.status === 401) await refresh();
  } finally {
    button.disabled = false;
  }
});

element("trial-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const prompt = element("trial-message").value.trim();
  if (!prompt) {
    feedback("trial-feedback", "请输入试聊消息。", true);
    return;
  }
  element("trial-form").dataset.busy = "true";
  element("trial-send").disabled = true;
  feedback("trial-feedback", "正在等待模型回复…");
  try {
    const result = await api("/api/model/test", { method: "POST", body: { prompt } });
    element("trial-empty").hidden = true;
    element("trial-result").hidden = false;
    element("trial-question").textContent = prompt;
    element("trial-reply").textContent = result.reply;
    element("trial-meta").textContent = `用时 ${result.elapsed_ms} ms`;
    feedback("trial-feedback");
  } catch (error) {
    feedback("trial-feedback", error.message, true);
  } finally {
    delete element("trial-form").dataset.busy;
    element("trial-send").disabled = !(savedSettings?.model_base_url && savedSettings.model_name);
    await refresh();
  }
});

const runStatuses = {
  denied: "无权限或工具不存在", invalid_arguments: "参数无效", pending: "排队中", running: "运行中", completed: "已完成", failed: "失败",
  cancelled: "已取消", timed_out: "已超时", limit_reached: "达到上限", interrupted: "已中断",
};
let runsRefreshing = false;
let runsSnapshot = [];
let selectedRunId = null;
let cancellingRun = false;
let backgroundJobsRefreshing = false;
let backgroundJobsSnapshot = [];
const backgroundJobActions = new Set();

function runStatus(status) {
  return runStatuses[status] || status || "未知";
}

function formatDuration(milliseconds) {
  const value = Number(milliseconds);
  if (!Number.isFinite(value) || value < 0) return "—";
  if (value < 1000) return Math.round(value) + " 毫秒";
  return (value / 1000).toFixed(value < 10000 ? 1 : 0) + " 秒";
}

function formatNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toLocaleString("zh-CN") : "—";
}

function formatRunStarted(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "开始时间未知";
  return new Date(value * 1000).toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  });
}

function makeText(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = value === undefined || value === null || value === "" ? "—" : String(value);
  return node;
}

function runCanCancel(run) {
  return run.status === "pending" || run.status === "running";
}

function renderRunStats(stats = {}) {
  element("run-stat-total").textContent = formatNumber(stats.total);
  element("run-stat-active").textContent = formatNumber(stats.active);
  element("run-stat-tokens").textContent = (runsSnapshot.some((r) => r.estimated) ? "≈ " : "") + formatNumber(stats.tokens);
  element("run-stat-duration").textContent = formatDuration(stats.avg_duration_ms);
}

function renderRunList() {
  const list = element("run-list");
  const runs = [...runsSnapshot].sort((a, b) => Number(b.started_at || 0) - Number(a.started_at || 0));
  const rows = runs.map((run) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "run-row";
    button.dataset.state = run.status || "";
    button.setAttribute("aria-pressed", String(run.run_id === selectedRunId));
    if (run.run_id === selectedRunId) button.classList.add("selected");
    button.addEventListener("click", () => {
      element("run-detail-panel").hidden = true;
      selectedRunId = run.run_id;
      renderRunList();
      loadRunDetail(run.run_id);
    });
    const main = document.createElement("span");
    main.className = "run-row-main";
    main.append(
      makeText("strong", "run-row-id", run.run_id),
      makeText("span", "run-row-owner", run.owner ? "发起人：" + run.owner : "未知发起人"),
    );
    const state = makeText("span", "status-pill", runStatus(run.status));
    state.dataset.state = run.status || "";
    const meta = document.createElement("span");
    meta.className = "run-row-meta";
    meta.append(
      makeText("span", "", run.phase ? "阶段 " + run.phase : "等待阶段"),
      makeText("span", "", formatNumber(run.calls) + " 次调用"),
      makeText("span", "", formatDuration(run.duration_ms)),
    );
    button.append(main, state, meta, makeText("time", "run-row-time", formatRunStarted(run.started_at)));
    return button;
  });
  list.replaceChildren(...rows);
  element("empty-runs").hidden = Boolean(rows.length);
  element("empty-runs").textContent = "暂无任务。";
  element("run-list-count").textContent = runs.length + " 项";
}

function addRunField(parent, label, value) {
  const item = document.createElement("div");
  item.className = "run-field";
  item.append(makeText("span", "run-field-label", label), makeText("strong", "run-field-value", value));
  parent.append(item);
}

function renderRunDetail(run) {
  const panel = element("run-detail-panel");
  const content = element("run-detail-content");
  panel.hidden = false;
  const cancel = element("cancel-run");
  cancel.hidden = !runCanCancel(run);
  cancel.disabled = cancellingRun;
  cancel.textContent = cancellingRun ? "正在取消…" : "取消任务";
  cancel.onclick = () => cancelRun(run.run_id);

  const heading = document.createElement("div");
  heading.className = "run-detail-summary";
  const status = makeText("span", "status-pill", runStatus(run.status));
  status.dataset.state = run.status || "";
  heading.append(makeText("strong", "run-detail-id", run.run_id), status);
  content.replaceChildren(heading);

  const fields = document.createElement("div");
  fields.className = "run-fields";
  addRunField(fields, "发起人", run.owner);
  addRunField(fields, "会话", run.session_key);
  addRunField(fields, "阶段", run.phase);
  addRunField(fields, "步骤", run.step);
  addRunField(fields, "工具调用", run.calls);
  addRunField(fields, "重试", run.retries);
  addRunField(fields, "Token", formatNumber(run.tokens));
  addRunField(fields, "用量来源", run.estimated ? "含估算" : run.tokens ? "模型服务" : "暂无用量");
  addRunField(fields, "开始时间", formatRunStarted(run.started_at));
  addRunField(fields, "运行时长", formatDuration(run.duration_ms));
  content.append(fields);

  const events = Array.isArray(run.events) ? run.events : [];
  content.append(makeText("h3", "trace-title", "执行轨迹 · " + events.length + " 条"));
  if (!events.length) {
    content.append(makeText("p", "empty-trace muted", "暂无执行轨迹。"));
    return;
  }
  const trace = document.createElement("ol");
  trace.className = "trace-list";
  for (const event of events) {
    const item = document.createElement("li");
    item.className = "trace-item";
    const top = document.createElement("div");
    top.className = "trace-top";
    const phaseStep = event.step ? event.phase + " · 第 " + event.step + " 轮" : event.phase;
    top.append(
      makeText("strong", "trace-phase", phaseStep || "执行步骤"),
      makeText("span", "trace-time muted", formatDuration(event.elapsed_ms)),
    );
    item.append(top);
    const details = document.createElement("div");
    details.className = "trace-meta";
    if (event.tool) details.append(makeText("span", "trace-tool", "工具：" + event.tool));
    if (event.outcome !== undefined && event.outcome !== null && event.outcome !== "") {
      details.append(makeText("span", "trace-outcome", "结果：" + runStatus(event.outcome)));
    }
    if (event.duration_ms !== undefined && event.duration_ms !== null) {
      details.append(makeText("span", "trace-duration", "耗时 " + formatDuration(event.duration_ms)));
    }
    if (event.tokens !== undefined && event.tokens !== null) {
      details.append(makeText("span", "trace-tokens", formatNumber(event.tokens) + " Token"));
    }
    item.append(details);
    trace.append(item);
  }
  content.append(trace);
}

async function loadRunDetail(runId) {
  if (!runId) return;
  try {
    const run = await api("/api/runs/" + encodeURIComponent(runId));
    if (selectedRunId !== runId) return;
    renderRunDetail(run);
    feedback("runs-feedback");
  } catch (error) {
    if (selectedRunId !== runId) return;
    feedback("runs-feedback", error.message, true);
  }
}

async function refreshRuns() {
  if (runsRefreshing || element("shell").hidden) return;
  runsRefreshing = true;
  const epoch = authEpoch;
  element("refresh-runs").disabled = true;
  try {
    const result = await api("/api/runs");
    if (epoch !== authEpoch) return;
    feedback("runs-feedback");
    runsSnapshot = Array.isArray(result.runs) ? result.runs : [];
    renderRunStats(result.stats || {});
    renderRunList();
    if (selectedRunId && runsSnapshot.some((run) => run.run_id === selectedRunId)) {
      await loadRunDetail(selectedRunId);
    } else if (selectedRunId) {
      selectedRunId = null;
      element("run-detail-panel").hidden = true;
    }
  } catch (error) {
    if (epoch !== authEpoch) return;
    feedback("runs-feedback", "任务列表暂时无法读取，请稍后刷新。", true);
  } finally {
    runsRefreshing = false;
    element("refresh-runs").disabled = false;
    void refreshBackgroundJobs();
  }
}

async function cancelRun(runId) {
  if (cancellingRun) return;
  cancellingRun = true;
  element("cancel-run").disabled = true;
  element("cancel-run").textContent = "正在取消…";
  feedback("runs-feedback");
  try {
    await api("/api/runs/" + encodeURIComponent(runId) + "/cancel", { method: "POST" });
    feedback("runs-feedback", "已发送取消请求。");
    await refreshRuns();
  } catch (error) {
    feedback("runs-feedback", error.message, true);
  } finally {
    cancellingRun = false;
    element("cancel-run").disabled = false;
    element("cancel-run").textContent = "取消任务";
  }
}

const backgroundJobStatusLabels = {
  queued: "排队中",
  running: "运行中",
  paused: "已暂停",
  waiting: "等待 QQ 确认",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  uncertain: "结果未确认",
};

function backgroundJobStatus(status) {
  return backgroundJobStatusLabels[status] || status || "未知";
}

function formatJobTime(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "—";
  return new Date(value * 1000).toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  });
}

function backgroundJobActionsFor(job) {
  const actions = [];
  if (job.status === "queued") {
    actions.push(["pause", "暂停"]);
    actions.push(["cancel", "取消"]);
    if (Number(job.priority) !== 1) actions.push(["promote", "提至高优先"]);
  } else if (job.status === "running") {
    actions.push(["pause", "暂停"]);
    actions.push(["cancel", "取消"]);
  } else if (job.status === "paused") {
    actions.push(["resume", "继续"]);
    actions.push(["cancel", "取消"]);
  } else if (job.status === "waiting") {
    actions.push(["cancel", "取消"]);
  }
  return actions;
}

function renderBackgroundJobs() {
  const jobs = [...backgroundJobsSnapshot].sort((a, b) => Number(b.created_at || 0) - Number(a.created_at || 0));
  const cards = jobs.map((job) => {
    const card = document.createElement("article");
    card.className = "background-job-row";
    const top = document.createElement("div");
    top.className = "background-job-top";
    const heading = document.createElement("div");
    heading.className = "background-job-heading";
    const id = makeText("strong", "background-job-id", job.job_id);
    id.title = job.job_id == null ? "" : String(job.job_id);
    const status = makeText("span", "status-pill", backgroundJobStatus(job.status));
    status.dataset.state = job.status || "";
    heading.append(id, status);
    const priority = makeText("span", "background-job-priority", Number(job.priority) === 1 ? "高优先" : "普通");
    priority.dataset.priority = Number(job.priority) === 1 ? "high" : "normal";
    top.append(heading, priority);
    card.append(top);

    const meta = document.createElement("div");
    meta.className = "background-job-meta";
    meta.append(
      makeText("span", "", job.owner ? "发起人：" + job.owner : "发起人未知"),
      makeText("span", "", job.session_key ? "会话：" + job.session_key : "会话未知"),
      makeText("span", "", job.phase ? "阶段：" + job.phase : "阶段：—"),
      makeText("span", "", job.step ? "步骤：" + job.step : "步骤：—"),
      makeText("span", "", "创建：" + formatJobTime(job.created_at)),
      makeText("span", "", "计划：" + formatJobTime(job.due_at)),
    );
    if (job.run_id) meta.append(makeText("span", "", "运行：" + job.run_id));
    card.append(meta);

    if (job.status === "waiting") {
      card.append(makeText("p", "background-job-note muted", "此任务需在 QQ 中回复确认后继续。"));
    }
    const actionList = backgroundJobActionsFor(job);
    if (actionList.length) {
      const actions = document.createElement("div");
      actions.className = "background-job-actions";
      for (const [action, label] of actionList) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "button background-job-action";
        button.textContent = backgroundJobActions.has(job.job_id) ? "处理中…" : label;
        button.disabled = backgroundJobActions.has(job.job_id);
        button.addEventListener("click", () => actOnBackgroundJob(job.job_id, action));
        actions.append(button);
      }
      card.append(actions);
    }
    return card;
  });
  element("background-job-list").replaceChildren(...cards);
  element("empty-background-jobs").hidden = Boolean(cards.length);
  element("empty-background-jobs").textContent = "暂无后台任务。";
  element("background-jobs-count").textContent = jobs.length + " 项 · 每 4 秒更新";
}

async function refreshBackgroundJobs() {
  if (backgroundJobsRefreshing || element("shell").hidden) return false;
  backgroundJobsRefreshing = true;
  const epoch = authEpoch;
  const button = element("refresh-background-jobs");
  button.disabled = true;
  try {
    const result = await api("/api/jobs");
    if (epoch !== authEpoch || element("shell").hidden) return false;
    backgroundJobsSnapshot = Array.isArray(result.jobs) ? result.jobs : [];
    renderBackgroundJobs();
    feedback("background-jobs-feedback");
    return true;
  } catch (error) {
    if (epoch !== authEpoch) return false;
    if (error.status === 401) {
      showLogin(true);
      feedback("login-feedback", "登录已过期，请重新登录。");
    } else {
      feedback("background-jobs-feedback", "后台任务暂时无法读取，请稍后刷新。", true);
    }
    return false;
  } finally {
    backgroundJobsRefreshing = false;
    button.disabled = false;
  }
}

async function actOnBackgroundJob(jobId, action) {
  if (backgroundJobActions.has(jobId) || element("shell").hidden) return;
  backgroundJobActions.add(jobId);
  feedback("background-jobs-feedback");
  renderBackgroundJobs();
  const epoch = authEpoch;
  try {
    await api("/api/jobs/" + encodeURIComponent(jobId) + "/" + encodeURIComponent(action), { method: "POST" });
    const updated = await refreshBackgroundJobs();
    if (epoch === authEpoch && updated) feedback("background-jobs-feedback", "后台任务操作已提交。");
  } catch (error) {
    if (epoch !== authEpoch) return;
    if (error.status === 401) {
      showLogin(true);
      feedback("login-feedback", "登录已过期，请重新登录。");
    } else {
      feedback("background-jobs-feedback", error.message || "后台任务操作失败。", true);
    }
  } finally {
    backgroundJobActions.delete(jobId);
    if (epoch === authEpoch && !element("shell").hidden) renderBackgroundJobs();
  }
}
function updateNavigation() {
  const destination = location.hash || "#overview";
  document.querySelectorAll(".nav-item").forEach((link) => {
    if (link.getAttribute("href") === destination) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  });
}
window.addEventListener("hashchange", updateNavigation);
updateNavigation();
async function loadPlugins(action = "") {
  const epoch = authEpoch;
  const panel = element("plugins");
  panel.inert = true;
  try {
    const items = await api("/api/plugins" + action, {method: action ? "POST" : "GET"});
    if (epoch !== authEpoch) return;
    const labels = {active:"运行中", disabled:"已停用", waiting:"等待依赖", failed:"启动失败", invalid:"清单无效"};
    const list = element("plugin-list");
    list.replaceChildren();
    if (!items.length) list.textContent = "未发现插件。请放入 plugins 目录后重新扫描。";
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "plugin-row";
      const info = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = item.name + " · " + labels[item.status];
      const detail = document.createElement("div");
      detail.className = "muted";
      detail.textContent = [item.id, item.version, ...item.commands, ...item.tools,
        ...item.services, item.error].filter(Boolean).join("  /  ");
      info.append(title, detail);
      row.append(info);
      function button(label, op) {
        const btn = document.createElement("button");
        btn.className = "button";
        btn.type = "button";
        btn.textContent = label;
        btn.onclick = () => loadPlugins("/" + item.id + "/" + op);
        row.append(btn);
      }
      if (item.enabled) button("重载", "reload");
      if (item.status !== "invalid") button(item.enabled ? "停用" : "启用", item.enabled ? "disable" : "enable");
      list.append(row);
    }
    feedback("plugin-feedback");
  } catch (err) {
    if (epoch === authEpoch) feedback("plugin-feedback", err.message, true);
  } finally {
    panel.inert = false;
  }
}

element("scan-plugins").onclick = () => loadPlugins("/scan");
refresh({ authenticate: true });
