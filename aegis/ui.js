/* AEGIS Phase 12A: human-friendly skill UI + preserved Phase 11B Advanced views. */

// ---------------------------------------------------------------------------
// DOM and API helpers
// ---------------------------------------------------------------------------

const el = id => document.getElementById(id);
const create = (tag, text = "", className = "") => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== "") node.textContent = String(text);
  return node;
};

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const API_MESSAGES = {
  403: "This local-only request was rejected.",
  404: "That item is no longer available.",
  409: "The action conflicts with the current task state. Refresh and try again.",
  410: "This action is intentionally disabled. Use the task workflow instead.",
  422: "The submitted fields were not accepted. Check the values and try again.",
  503: "The requested service is unavailable right now.",
};

async function requestJSON(path, options = {}) {
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch (_error) {
    data = null;
  }
  if (!response.ok) {
    const detail = data && typeof data.detail === "string" ? data.detail : "";
    // Server detail first: it says what to do next (e.g. "Add a project
    // first"); the generic per-status text is only a fallback.
    throw new ApiError(response.status, detail || API_MESSAGES[response.status] || "Request failed.");
  }
  return data;
}

function getJSON(path) {
  return requestJSON(path, {headers: {"Accept": "application/json"}});
}

function postJSON(path, payload = {}) {
  return requestJSON(path, {
    method: "POST",
    headers: {"Content-Type": "application/json", "Accept": "application/json"},
    body: JSON.stringify(payload),
  });
}

function clear(node) {
  node.replaceChildren();
}

function setText(id, value) {
  const node = el(id);
  if (node) node.textContent = value == null ? "" : String(value);
}

function showError(id, message) {
  const node = el(id);
  if (!node) return;
  clear(node);
  if (message) node.append(create("div", message, "error"));
}

function relativeTime(iso) {
  if (!iso) return "just now";
  const parsed = Date.parse(String(iso));
  if (Number.isNaN(parsed)) return String(iso);
  const diffSec = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
  if (diffSec < 45) return "just now";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  if (diffDay < 30) return `${diffDay}d ago`;
  return String(iso).slice(0, 10);
}

function greetingText() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning.";
  if (hour < 18) return "Good afternoon.";
  return "Good evening.";
}

const FRIENDLY_CHECK_META = {
  structure: {emoji: "📁", label: "Project structure"},
  docs: {emoji: "📘", label: "README"},
  license: {emoji: "⚖️", label: "License"},
  dependencies: {emoji: "📦", label: "Dependencies"},
  ci: {emoji: "🔁", label: "CI"},
  tests: {emoji: "🧪", label: "Test discovery"},
  large_files: {emoji: "🧱", label: "Large files"},
  secrets: {emoji: "🔒", label: "Secrets scan"},
  git: {emoji: "🌿", label: "Git"},
};

function friendlyTaskTitle(task) {
  const ws = task.workspace_id || "default";
  switch (task.kind) {
    case "project_health": return `Checked ${ws} project`;
    case "coding_analysis": return `Explained a file in ${ws}`;
    case "coding_patch": return `Proposed a change in ${ws}`;
    case "documents_report": return `Searched documents in ${ws}`;
    default: return String(task.kind || "Task");
  }
}

function friendlyStatusGlyph(status) {
  switch (String(status || "").toLowerCase()) {
    case "completed": return {glyph: "✓", cls: "ok"};
    case "awaiting_approval": return {glyph: "⚠", cls: "warn"};
    case "cancelled": return {glyph: "⊘", cls: "muted"};
    case "failed": return {glyph: "✕", cls: "bad"};
    case "running": return {glyph: "⏳", cls: "warn"};
    default: return {glyph: "•", cls: "muted"};
  }
}

function friendlyStatusPill(status) {
  const st = String(status || "").toLowerCase();
  if (st === "ok") return create("span", "ok", "pill ok");
  if (st === "warning") return create("span", "warning", "pill warn");
  if (st === "missing" || st === "error") return create("span", st, "pill bad");
  return create("span", st || "info", "pill info");
}

function statusTone(value) {
  const status = String(value || "").toLowerCase();
  if (["ok", "completed", "verified", "approved", "connected", "running", "executed"].includes(status)) return "ok";
  if (["warning", "awaiting_approval", "pending", "paused", "paused_unknown", "unknown", "missing"].includes(status)) return "warn";
  if (["failed", "cancelled", "unavailable", "error", "rejected"].includes(status)) return "bad";
  if (["info", "consumed"].includes(status)) return "info";
  return "";
}

function shortTime(iso) {
  if (!iso) return "—";
  const text = String(iso);
  return text.length >= 19 ? text.slice(0, 19).replace("T", " ") + " UTC" : text;
}

const SCANNER_LABELS = {
  structure: "Project structure",
  docs: "Documentation",
  license: "License",
  dependencies: "Dependencies",
  ci: "CI configuration",
  tests: "Test discovery",
  large_files: "Large files",
  secrets: "Secret scanning",
  git: "Git metadata",
};

function pill(value) {
  return create("span", value || "unknown", `pill ${statusTone(value)}`.trim());
}

function appendDetail(parent, label, value) {
  const line = create("span", "", "detail-line");
  const strong = create("strong", `${label}:`);
  line.append(strong, document.createTextNode(` ${value == null ? "—" : value}`));
  parent.append(line);
}

// ---------------------------------------------------------------------------
// Application state and navigation
// ---------------------------------------------------------------------------

const state = {
  selectedWorkspace: null,
  workspaces: [],
  workspaceOverviews: {},
  activeView: "home",
  tasks: [],
  taskFilterWorkspace: null,
  selectedTask: null,
  selectedProposals: [],
  pendingApprovals: [],
  providers: [],
  agentStatus: null,
  health: null,
  activeReport: null,
  activeHealthTaskId: null,
  approvalModal: null,
  approvalInFlight: false,
  codingTab: "explorer",
  explorerPath: "",
  explorerParent: null,
  activeFile: null,
  activePlan: null,
  activePatchTaskId: null,
  activePatchPreview: null,
  chatHistory: [],
  refreshInFlight: false,
  pollTimer: null,
};

const ALL_VIEWS = [
  "home",
  "skill-health",
  "health-result",
  "generic-result",
  "chat",
  "settings",
  "tasks",
  "projects",
  "coding",
  "studio",
];
const ADVANCED_VIEWS = new Set(["tasks", "projects", "coding", "studio"]);

function setAdvancedExpanded(expanded) {
  const nav = el("advancedNav");
  const toggle = el("advancedToggle");
  const caret = el("advancedCaret");
  if (!nav || !toggle || !caret) return;
  nav.hidden = !expanded;
  toggle.setAttribute("aria-expanded", String(expanded));
  caret.textContent = expanded ? "▾" : "▸";
}

function showView(name) {
  if (!ALL_VIEWS.includes(name)) name = "home";
  state.activeView = name;
  for (const view of ALL_VIEWS) {
    const node = el(`view-${view}`);
    if (node) node.hidden = view !== name;
  }
  if (ADVANCED_VIEWS.has(name)) {
    setAdvancedExpanded(true);
  }
  document.querySelectorAll("[data-view]").forEach(button => {
    const active = button.dataset.view === name;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  if (name === "home") loadHomeView();
  if (name === "skill-health") openSkillHealthView();
  if (name === "settings") loadSettingsView();
  if (name === "tasks") loadTasks();
  if (name === "projects") loadProjectsView();
  if (name === "coding") loadCodingView();
}

function updateTopbarContext() {
  const ws = state.selectedWorkspace;
  setText("topbarContext", ws ? `Workspace: ${ws}` : "Workspace: —");
}

function setSelectedWorkspace(workspaceId, {refresh = true} = {}) {
  state.selectedWorkspace = workspaceId || null;
  const select = el("workspaceSelect");
  if (select && workspaceId && select.value !== workspaceId) {
    select.value = workspaceId;
  }
  updateTopbarContext();
  if (refresh && state.activeView === "projects") loadActiveProjectOverview();
  if (refresh && state.activeView === "coding") loadCodingView();
}

function bindNavigation() {
  document.querySelectorAll("[data-view]").forEach(button => {
    button.addEventListener("click", () => showView(button.dataset.view));
  });
  document.querySelectorAll("[data-view-link]").forEach(button => {
    button.addEventListener("click", () => showView(button.dataset.viewLink));
  });
}

// ---------------------------------------------------------------------------
// Dashboard and status
// ---------------------------------------------------------------------------

function renderWorkspaceSelect(workspaces) {
  state.workspaces = Array.isArray(workspaces) ? workspaces : [];
  const select = el("workspaceSelect");
  clear(select);
  if (!state.workspaces.length) {
    select.append(create("option", "No configured workspace"));
    select.disabled = true;
    state.selectedWorkspace = null;
    updateTopbarContext();
    return;
  }
  state.workspaces.forEach(item => {
    const option = create("option", item.description ? `${item.id} · ${item.description}` : item.id);
    option.value = item.id;
    select.append(option);
  });
  select.disabled = false;
  const stillValid = state.selectedWorkspace && state.workspaces.some(item => item.id === state.selectedWorkspace);
  state.selectedWorkspace = stillValid ? state.selectedWorkspace : state.workspaces[0].id;
  select.value = state.selectedWorkspace;
  updateTopbarContext();
}

function renderStatusCards() {
  const agent = state.agentStatus;
  const connected = Boolean(agent && agent.connected);
  const hostedUsed = state.providers.some(
    p => p.kind !== "llama_cpp" && p.usage_today && p.usage_today.requests > 0
  );
  const chip = el("modelChip");
  const chatChip = el("chatModelStatus");
  const modelLabel = agent && agent.model ? agent.model : "local model";
  const chipText = connected
    ? `Running locally · ${modelLabel}`
    : "Local model offline · setup";
  const chipTitle = connected
    ? (hostedUsed ? "Local model connected; hosted provider also used today." : "Running locally via llama.cpp on loopback.")
    : "Local model is offline. Start llama.cpp on port 9931 or check Settings.";
  [chip, chatChip].forEach(node => {
    if (!node) return;
    clear(node);
    node.title = chipTitle;
    const dot = create("span", "", `status-dot ${connected ? "ok" : "warn"}`.trim());
    node.append(dot, document.createTextNode(chipText));
  });
}

function renderRecentTasks() {
  // Legacy Dashboard list removed in Phase 12A; render Home recent work if present.
  renderHomeRecentWork();
}

function renderPendingApprovals() {
  renderHomePendingBanner();
}

async function safeGet(path, errors) {
  try {
    return await getJSON(path);
  } catch (error) {
    errors.push(error.message);
    return null;
  }
}

async function hydratePendingApprovals(tasks, errors) {
  const pending = [];
  for (const task of tasks.filter(item => item.status === "awaiting_approval").slice(0, 10)) {
    const detail = await safeGet(`/tasks/${encodeURIComponent(task.id)}`, errors);
    if (!detail || !Array.isArray(detail.proposals)) continue;
    for (const proposal of detail.proposals) {
      const current = await safeGet(`/proposals/${encodeURIComponent(proposal.id)}`, errors);
      if (current && ["pending", "approved"].includes(current.status)) {
        pending.push({task, proposal: {...proposal, status: current.status}});
      }
    }
  }
  state.pendingApprovals = pending;
}

function renderTaskList() {
  const target = el("taskList");
  clear(target);
  const filtered = state.taskFilterWorkspace
    ? state.tasks.filter(task => (task.workspace_id || "default") === state.taskFilterWorkspace)
    : state.tasks;
  filtered.forEach(task => {
    const row = create("div", "", "list-row");
    const button = create("button", `${task.kind} · ${task.status}`, "ghost");
    button.addEventListener("click", () => loadTaskDetails(task.id));
    row.append(button, create("span", task.workspace_id || "default", "meta"));
    target.append(row);
  });
}

async function refreshTaskList(errors = []) {
  const data = await safeGet("/tasks", errors);
  if (data && Array.isArray(data.tasks)) state.tasks = data.tasks;
  renderTaskList();
  renderRecentTasks();
  await hydratePendingApprovals(state.tasks, errors);
  renderPendingApprovals();
  renderStatusCards();
}

async function refreshOverview() {
  if (state.refreshInFlight) return;
  state.refreshInFlight = true;
  const errors = [];
  try {
    const [health, agent, providers, workspaces] = await Promise.all([
      safeGet("/health", errors),
      safeGet("/agent/status", errors),
      safeGet("/providers", errors),
      safeGet("/workspaces", errors),
    ]);
    if (health) state.health = health;
    if (agent) state.agentStatus = agent;
    if (providers && Array.isArray(providers.providers)) state.providers = providers.providers;
    if (workspaces && Array.isArray(workspaces.workspaces)) renderWorkspaceSelect(workspaces.workspaces);
    await refreshTaskList(errors);
    renderStatusCards();
    showError("homeError", errors.length ? errors[0] : "");
  } finally {
    state.refreshInFlight = false;
  }
}

function startPolling() {
  if (state.pollTimer || document.hidden) return;
  state.pollTimer = window.setInterval(() => {
    if (state.activeView === "home" && !document.hidden && !state.approvalInFlight) {
      refreshOverview();
    }
  }, 15000);
}

function syncPolling() {
  if (document.hidden) {
    if (state.pollTimer) window.clearInterval(state.pollTimer);
    state.pollTimer = null;
  } else {
    startPolling();
  }
}

// ---------------------------------------------------------------------------
// Tasks, proposals, approvals, and execution
// ---------------------------------------------------------------------------

function renderTaskDetail() {
  const target = el("taskDetail");
  clear(target);
  if (!state.selectedTask) {
    target.append(create("div", "Select a task to inspect its steps and proposals.", "muted"));
    return;
  }
  const task = state.selectedTask.task || {};
  const wrapper = create("div", "", "detail-grid");
  const heading = create("div", "", "panel-head");
  const headLeft = create("div", "", "actions");
  headLeft.append(create("h2", task.kind || "Task"), pill(task.status));
  heading.append(headLeft);
  if (["pending", "running", "awaiting_approval", "paused", "paused_unknown"].includes(task.status)) {
    const cancelBtn = create("button", "Cancel task", "danger");
    cancelBtn.type = "button";
    cancelBtn.addEventListener("click", async () => {
      cancelBtn.disabled = true;
      try {
        await postJSON(`/tasks/${encodeURIComponent(task.id)}/cancel`, {});
        await loadTaskDetails(task.id);
        await refreshTaskList([]);
      } catch (error) {
        showError("tasksError", error.message);
        cancelBtn.disabled = false;
      }
    });
    heading.append(cancelBtn);
  }
  wrapper.append(heading);
  const identity = create("div", "", "detail-line");
  appendDetail(identity, "ID", task.id);
  appendDetail(identity, "Workspace", task.workspace_id);
  appendDetail(identity, "Created", task.created_at);
  appendDetail(identity, "Updated", task.updated_at);
  wrapper.append(identity);

  const stepsPanel = create("section", "", "panel");
  stepsPanel.append(create("h3", "Execution steps"));
  const steps = Array.isArray(state.selectedTask.steps) ? state.selectedTask.steps : [];
  if (!steps.length) stepsPanel.append(create("p", "No steps recorded.", "muted"));
  steps.forEach(step => {
    const row = create("div", "", "step-row");
    const name = create("div", "", "proposal-summary");
    name.append(create("strong", step.step_id || "step"), create("div", step.tool_name || "tool", "meta"));
    if (step.verification) {
      name.append(create("div", `Verification: ${JSON.stringify(step.verification)}`, "meta"));
    }
    row.append(name, pill(step.status), create("span", `${step.risk || "read"} · ${step.data_class || "project"}`, "meta"));
    stepsPanel.append(row);
  });
  wrapper.append(stepsPanel);

  const receiptPanel = create("section", "", "panel");
  receiptPanel.append(create("h3", "Execution result and receipt"));
  const receiptActions = create("div", "", "actions");
  if (task.kind === "project_health" && task.status === "completed") {
    const viewReportBtn = create("button", "View Health report");
    viewReportBtn.addEventListener("click", () => {
      if (task.workspace_id) setSelectedWorkspace(task.workspace_id, {refresh: false});
      showView("projects");
      loadProjectReport(task.id);
    });
    receiptActions.append(viewReportBtn);
    receiptPanel.append(receiptActions);
  }
  const result = task.result || state.selectedTask.run_receipt;
  if (result && Object.keys(result).length) {
    receiptPanel.append(create("div", JSON.stringify(result, null, 2), "output"));
  } else {
    receiptPanel.append(create("p", "No execution result recorded yet.", "muted"));
  }
  wrapper.append(receiptPanel);

  const eventsPanel = create("section", "", "panel");
  eventsPanel.append(create("h3", "Task events"));
  const events = Array.isArray(state.selectedTask.events) ? state.selectedTask.events : [];
  if (!events.length) {
    eventsPanel.append(create("p", "No events recorded.", "muted"));
  } else {
    events.slice(-30).forEach(ev => {
      const row = create("div", "", "event-row");
      row.append(pill(ev.event_type));
      const detail = create("div");
      const meta = [shortTime(ev.ts), ev.step_id ? `step: ${ev.step_id}` : ""].filter(Boolean).join(" · ");
      detail.append(create("div", meta, "meta"));
      if (ev.payload && Object.keys(ev.payload).length) {
        detail.append(create("div", JSON.stringify(ev.payload), "meta mono"));
      }
      row.append(detail);
      eventsPanel.append(row);
    });
  }
  wrapper.append(eventsPanel);

  const proposalsPanel = create("section", "", "panel");
  proposalsPanel.append(create("h3", "Proposals"));
  if (!state.selectedProposals.length) proposalsPanel.append(create("p", "No proposals recorded.", "muted"));
  state.selectedProposals.forEach(proposal => {
    const row = create("div", "", "proposal-row");
    const info = create("div", "", "proposal-summary");
    info.append(create("strong", proposal.summary || proposal.id), create("div", `Expires ${proposal.expires_at || "unknown"}`, "meta"));
    info.append(create("div", `${proposal.id} · ${proposal.tool_name || "tool"} · ${proposal.risk || "unknown"} risk · ${proposal.data_class || "unknown"} data`, "meta"));
    if (proposal.action_hash) {
      info.append(create("div", `Action hash: ${proposal.action_hash.slice(0, 20)}…`, "meta mono"));
    }
    const actions = create("div", "", "proposal-actions");
    const approve = create("button", "Approve");
    const reject = create("button", "Reject", "danger");
    const execute = create("button", "Execute", "primary");
    approve.disabled = proposal.status !== "pending";
    reject.disabled = proposal.status !== "pending";
    execute.disabled = proposal.status !== "approved";
    approve.addEventListener("click", event => handleProposalAction(proposal.id, "approve", event.currentTarget));
    reject.addEventListener("click", event => handleProposalAction(proposal.id, "reject", event.currentTarget));
    execute.addEventListener("click", event => handleProposalAction(proposal.id, "execute", event.currentTarget));
    actions.append(approve, reject, execute, pill(proposal.status));
    row.append(info, actions);
    proposalsPanel.append(row);
    if (proposal.patch_preview) {
      const previewWrap = create("div", "", "detail-grid");
      previewWrap.style.marginBottom = "12px";
      previewWrap.append(renderPatchPreviewBlock(proposal.patch_preview));
      const openInCoding = create("button", "Open patch in Coding workspace", "ghost");
      openInCoding.type = "button";
      openInCoding.addEventListener("click", () => {
        if (task.workspace_id) setSelectedWorkspace(task.workspace_id, {refresh: false});
        showView("coding");
        switchCodingTab("patch");
        loadPatchLifecycleTask(task.id);
      });
      previewWrap.append(openInCoding);
      proposalsPanel.append(previewWrap);
    }
  });
  wrapper.append(proposalsPanel);
  target.append(wrapper);
}

async function loadTaskDetails(taskId) {
  showError("tasksError", "");
  try {
    const detail = await getJSON(`/tasks/${encodeURIComponent(taskId)}`);
    const proposals = [];
    for (const proposal of detail.proposals || []) {
      try {
        const current = await getJSON(`/proposals/${encodeURIComponent(proposal.id)}`);
        proposals.push({...proposal, status: current.status});
      } catch (error) {
        proposals.push({...proposal, status: "unavailable", status_error: error.message});
      }
    }
    state.selectedTask = detail;
    state.selectedProposals = proposals;
    renderTaskDetail();
  } catch (error) {
    state.selectedTask = null;
    state.selectedProposals = [];
    renderTaskDetail();
    showError("tasksError", error.message);
  }
}

async function handleProposalAction(proposalId, action, button) {
  button.disabled = true;
  try {
    if (action === "approve") await postJSON(`/proposals/${encodeURIComponent(proposalId)}/approve`, {confirm_destructive: false});
    if (action === "reject") await postJSON(`/proposals/${encodeURIComponent(proposalId)}/reject`, {});
    if (action === "execute") await postJSON(`/proposals/${encodeURIComponent(proposalId)}/execute`, {});
    if (state.selectedTask && state.selectedTask.task) {
      await loadTaskDetails(state.selectedTask.task.id);
      await refreshTaskList([]);
    }
  } catch (error) {
    showError("tasksError", error.message);
    button.disabled = false;
  }
}

async function loadTasks() {
  const errors = [];
  await refreshTaskList(errors);
  showError("tasksError", errors.length ? errors[0] : "");
}

// ---------------------------------------------------------------------------
// Phase 12A: Home, Skill Form, Approval Modal, Friendly Result, Add Project
// ---------------------------------------------------------------------------

function renderHomePendingBanner() {
  const banner = el("pendingBanner");
  const text = el("pendingBannerText");
  if (!banner || !text) return;
  const count = state.pendingApprovals.filter(
    item => item.proposal && item.proposal.status === "pending"
  ).length;
  if (count === 0) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  text.textContent = count === 1
    ? "1 thing is waiting for your OK."
    : `${count} things are waiting for your OK.`;
}

function renderHomeRecentWork() {
  const container = el("homeRecentWork");
  if (!container) return;
  clear(container);
  const sorted = [...state.tasks]
    .sort((a, b) => String(b.updated_at || b.created_at || "").localeCompare(String(a.updated_at || a.created_at || "")))
    .slice(0, 5);
  if (!sorted.length) {
    container.append(create("p", "No recent work yet. Pick a skill above to get started.", "meta"));
    return;
  }
  sorted.forEach(task => {
    const row = create("div", "", "recent-row");
    const info = friendlyStatusGlyph(task.status);
    const glyph = create("span", info.glyph, `status-glyph ${info.cls}`);
    glyph.title = task.status || "";
    const title = create("span", friendlyTaskTitle(task), "recent-title");
    const when = create("span", relativeTime(task.updated_at || task.created_at), "meta recent-time");
    const viewBtn = create("button", "View", "ghost");
    viewBtn.type = "button";
    viewBtn.addEventListener("click", () => openRecentWorkItem(task));
    row.append(glyph, title, when, viewBtn);
    container.append(row);
  });
}

async function openRecentWorkItem(task) {
  showError("homeError", "");
  if (task.status === "awaiting_approval") {
    try {
      const detail = await getJSON(`/tasks/${encodeURIComponent(task.id)}`);
      const pending = (detail.proposals || []).find(p => p.status === "pending" || p.status === "approved");
      if (pending) {
        openApprovalModal({
          taskId: task.id,
          proposalId: pending.id,
          summary: pending.summary || "",
          toolName: pending.tool_name || "",
          workspaceId: task.workspace_id || state.selectedWorkspace,
          alreadyApproved: pending.status === "approved",
        });
        return;
      }
    } catch (error) {
      showError("homeError", error.message);
      return;
    }
  }
  if (task.status === "completed") {
    if (task.kind === "project_health") {
      await openFriendlyHealthResult(task.id);
      return;
    }
    await openGenericResult(task.id);
    return;
  }
  showView("tasks");
  loadTaskDetails(task.id);
}

function loadHomeView() {
  setText("greetingHeading", greetingText());
  refreshOverview();
}

function openSkillHealthView(prefillWorkspace = null) {
  showError("skillHealthError", "");
  const select = el("skillHealthWorkspace");
  clear(select);
  if (!state.workspaces.length) {
    select.append(create("option", "No configured workspace"));
    select.disabled = true;
    el("skillHealthSubmitBtn").disabled = true;
    showError("skillHealthError", "Add a project first using + Add project in the sidebar.");
    return;
  }
  state.workspaces.forEach(item => {
    const opt = create("option", item.description ? `${item.id} · ${item.description}` : item.id);
    opt.value = item.id;
    select.append(opt);
  });
  select.disabled = false;
  el("skillHealthSubmitBtn").disabled = false;
  const target = prefillWorkspace || state.selectedWorkspace || state.workspaces[0].id;
  if (state.workspaces.some(item => item.id === target)) {
    select.value = target;
  }
}

async function submitSkillHealthForm(event) {
  event.preventDefault();
  const workspaceId = el("skillHealthWorkspace").value;
  if (!workspaceId) return;
  const modelSummary = Boolean(el("skillHealthModelSummary").checked);
  const btn = el("skillHealthSubmitBtn");
  btn.disabled = true;
  showError("skillHealthError", "");
  try {
    const created = await postJSON("/tasks", {
      kind: "project_health",
      workspace_id: workspaceId,
      inputs: {model_summary: modelSummary},
    });
    if (created.proposal && created.proposal.proposal_id) {
      openApprovalModal({
        taskId: created.task_id,
        proposalId: created.proposal.proposal_id,
        summary: created.proposal.summary || "",
        toolName: "report.write",
        workspaceId,
        alreadyApproved: false,
      });
    } else {
      await openFriendlyHealthResult(created.task_id);
    }
  } catch (error) {
    showError("skillHealthError", error.message);
  } finally {
    btn.disabled = false;
  }
}

// --- Approval Modal (the Seal / Gate) ---

function deriveApprovalHeading(summary, toolName) {
  if (toolName === "report.write") {
    return "AEGIS wants to save a report";
  }
  if (typeof summary === "string" && summary.trim()) {
    const first = summary.split(/[.:\n]/, 1)[0]
      .replace(/[0-9a-f]{24,}/gi, "")
      .replace(/\s+/g, " ")
      .trim();
    if (first.length >= 6 && first.length <= 70 && !/\btask\b/i.test(first)) {
      return first;
    }
  }
  return "AEGIS needs your OK to continue";
}

function extractReportFilenames(summary) {
  if (typeof summary !== "string") return [];
  const matches = summary.match(/health-[0-9]{8}T[0-9]{6}Z\.(?:txt|json)/g);
  return matches ? [...new Set(matches)] : [];
}

function openApprovalModal(ctx) {
  state.approvalModal = ctx;
  state.approvalInFlight = false;
  const backdrop = el("approvalModalBackdrop");
  const meta = el("approvalModalMeta");
  const bullets = el("approvalModalBullets");
  const extra = el("approvalModalExtraActions");
  clear(meta);
  clear(bullets);
  clear(extra);
  extra.hidden = true;
  showError("approvalModalError", "");

  setText("approvalModalTitle", deriveApprovalHeading(ctx.summary, ctx.toolName));

  const files = extractReportFilenames(ctx.summary);
  if (files.length) {
    appendDetail(meta, "File", files.join(", "));
  } else if (ctx.summary) {
    appendDetail(meta, "Action", ctx.summary.replace(/\(task [^)]+\)/gi, "").trim());
  }
  appendDetail(meta, "Where", "in your AEGIS data folder");

  if (ctx.toolName === "report.write" || !ctx.toolName) {
    [
      "This will NOT modify your code",
      "Nothing will be sent to the internet",
      "You can delete the report afterwards",
    ].forEach(line => {
      const li = create("li");
      li.append(create("span", "✓", "reassure-check"), document.createTextNode(line));
      bullets.append(li);
    });
  } else {
    const li = create("li");
    li.append(create("span", "✓", "reassure-check"), document.createTextNode("Only this approved action will run"));
    bullets.append(li);
  }

  const cancelBtn = el("approvalCancelBtn");
  const contBtn = el("approvalContinueBtn");
  cancelBtn.disabled = false;
  contBtn.disabled = false;
  clear(cancelBtn);
  cancelBtn.textContent = "Cancel";
  clear(contBtn);
  contBtn.textContent = "Continue";

  backdrop.hidden = false;
  contBtn.focus();
}

function closeApprovalModal() {
  el("approvalModalBackdrop").hidden = true;
  state.approvalModal = null;
  state.approvalInFlight = false;
}

function setButtonLoading(btn, label, loading) {
  clear(btn);
  if (loading) {
    btn.append(create("span", "", "spinner"), document.createTextNode(label));
  } else {
    btn.textContent = label;
  }
}

async function handleApprovalCancel() {
  if (!state.approvalModal || state.approvalInFlight) return;
  const ctx = state.approvalModal;
  state.approvalInFlight = true;
  const cancelBtn = el("approvalCancelBtn");
  const contBtn = el("approvalContinueBtn");
  cancelBtn.disabled = true;
  contBtn.disabled = true;
  setButtonLoading(cancelBtn, "Cancelling…", true);
  try {
    await postJSON(`/proposals/${encodeURIComponent(ctx.proposalId)}/reject`, {});
    closeApprovalModal();
    showView("home");
  } catch (error) {
    if (error.status === 409) {
      closeApprovalModal();
      showError("homeError", "This action is no longer available.");
      showView("home");
    } else {
      showError("approvalModalError", error.message);
      cancelBtn.disabled = false;
      contBtn.disabled = false;
      setButtonLoading(cancelBtn, "Cancel", false);
    }
  } finally {
    state.approvalInFlight = false;
  }
}

async function handleApprovalContinue() {
  if (!state.approvalModal || state.approvalInFlight) return;
  const ctx = state.approvalModal;
  state.approvalInFlight = true;
  const cancelBtn = el("approvalCancelBtn");
  const contBtn = el("approvalContinueBtn");
  const extra = el("approvalModalExtraActions");
  clear(extra);
  extra.hidden = true;
  showError("approvalModalError", "");
  cancelBtn.disabled = true;
  contBtn.disabled = true;
  setButtonLoading(contBtn, "Working…", true);

  let approvedNow = Boolean(ctx.alreadyApproved);
  try {
    if (!approvedNow) {
      await postJSON(`/proposals/${encodeURIComponent(ctx.proposalId)}/approve`, {confirm_destructive: false});
      approvedNow = true;
      ctx.alreadyApproved = true;
    }
  } catch (error) {
    state.approvalInFlight = false;
    setButtonLoading(contBtn, "Continue", false);
    if (error.status === 409) {
      showError("approvalModalError", "This action is no longer available.");
      const retry = create("button", "Try again", "link-btn");
      retry.type = "button";
      retry.addEventListener("click", () => {
        closeApprovalModal();
        showView("skill-health");
        openSkillHealthView(ctx.workspaceId);
      });
      extra.append(retry);
      extra.hidden = false;
    } else {
      showError("approvalModalError", error.message);
      cancelBtn.disabled = false;
      contBtn.disabled = false;
    }
    return;
  }

  try {
    await postJSON(`/proposals/${encodeURIComponent(ctx.proposalId)}/execute`, {});
    const taskId = ctx.taskId;
    const toolName = ctx.toolName;
    closeApprovalModal();
    if (toolName === "report.write" || !toolName) {
      await openFriendlyHealthResult(taskId);
    } else {
      await openGenericResult(taskId);
    }
    refreshTaskList([]);
  } catch (error) {
    state.approvalInFlight = false;
    setButtonLoading(contBtn, "Continue", false);
    if (error.status === 409) {
      showError("approvalModalError", "This action is no longer available.");
      const retry = create("button", "Try again", "link-btn");
      retry.type = "button";
      retry.addEventListener("click", () => {
        closeApprovalModal();
        showView("skill-health");
        openSkillHealthView(ctx.workspaceId);
      });
      extra.append(retry);
      extra.hidden = false;
    } else {
      showError("approvalModalError", `Approved, but execution failed: ${error.message}`);
    }
    const advBtn = create("button", "View in Advanced → Tasks", "ghost");
    advBtn.type = "button";
    advBtn.addEventListener("click", () => {
      closeApprovalModal();
      showView("tasks");
      loadTaskDetails(ctx.taskId);
    });
    extra.append(advBtn);
    extra.hidden = false;
  }
}

// --- Friendly Project Health Result View ---

async function openFriendlyHealthResult(taskId) {
  state.activeHealthTaskId = taskId;
  state.activeView = "health-result";
  for (const view of ALL_VIEWS) {
    const node = el(`view-${view}`);
    if (node) node.hidden = view !== "health-result";
  }
  showError("healthResultError", "");
  setText("healthVerdictHeading", "Loading report…");
  setText("healthVerdictSub", "");
  clear(el("healthBadges"));
  clear(el("healthFindingsGrid"));
  el("healthModelNote").hidden = true;
  el("healthTechDetails").open = false;

  try {
    const [detail, reportPayload] = await Promise.all([
      getJSON(`/tasks/${encodeURIComponent(taskId)}`),
      getJSON(`/tasks/${encodeURIComponent(taskId)}/report`),
    ]);
    const report = reportPayload.report || {};
    const findings = Array.isArray(report.findings) ? report.findings : [];
    const statuses = findings.map(f => String(f.status || "").toLowerCase());
    let verdict = "Your project looks healthy.";
    if (statuses.some(s => s === "missing" || s === "error")) {
      verdict = "Your project needs attention.";
    } else if (statuses.some(s => s === "warning")) {
      verdict = "Your project looks mostly healthy.";
    }
    setText("healthVerdictHeading", verdict);
    const ws = report.workspace_id || (detail.task && detail.task.workspace_id) || "project";
    const when = relativeTime(report.generated_at || (detail.task && detail.task.updated_at));
    setText("healthVerdictSub", `Checked ${ws} ${when}. No files were changed.`);
    state.selectedWorkspace = state.selectedWorkspace || ws;

    const badges = el("healthBadges");
    badges.append(
      create("span", reportPayload.verified ? "✓ Verified" : "Hash unrecorded", `pill ${reportPayload.verified ? "ok" : "warn"}`),
      create("span", report.model_used ? "Used local AI" : "✓ No AI used", `pill ${report.model_used ? "warn" : "ok"}`),
      create("span", "Tests not executed (detection only)", "pill info"),
    );

    const modelNote = el("healthModelNote");
    if (report.model_used && report.model_summary) {
      modelNote.textContent = report.model_summary;
      modelNote.hidden = false;
    } else {
      modelNote.hidden = true;
    }

    const grid = el("healthFindingsGrid");
    findings.forEach(item => {
      const meta = FRIENDLY_CHECK_META[item.check] || {emoji: "•", label: item.check || "Check"};
      const card = create("article", "", "finding-card");
      const head = create("div", "", "finding-card-head");
      const title = create("div", "", "finding-card-title");
      title.append(create("span", meta.emoji), document.createTextNode(meta.label));
      head.append(title, friendlyStatusPill(item.status));
      card.append(head);
      card.append(create("p", item.message || "—", "meta"));
      const details = create("details", "", "check-details");
      details.append(create("summary", "▾ Inspect evidence & warnings"));
      details.append(create("pre", JSON.stringify(item.evidence || {}, null, 2)));
      card.append(details);
      grid.append(card);
    });

    const tech = {
      task_id: taskId,
      proposals: (detail.proposals || []).map(p => ({id: p.id, tool_name: p.tool_name, status: p.status})),
      run_receipt: (detail.task && detail.task.result && detail.task.result.run_receipt) || detail.run_receipt || {},
      events: detail.events || [],
    };
    setText("healthTechDetailsBody", JSON.stringify(tech, null, 2));
  } catch (error) {
    setText("healthVerdictHeading", "Could not load report.");
    showError("healthResultError", error.message);
  }
}

async function openGenericResult(taskId) {
  state.activeView = "generic-result";
  for (const view of ALL_VIEWS) {
    const node = el(`view-${view}`);
    if (node) node.hidden = view !== "generic-result";
  }
  const body = el("genericResultBody");
  clear(body);
  el("genericResultAdvBtn").onclick = () => {
    showView("tasks");
    loadTaskDetails(taskId);
  };
  try {
    const detail = await getJSON(`/tasks/${encodeURIComponent(taskId)}`);
    const task = detail.task || {};
    setText("genericResultTitle", friendlyTaskTitle(task));
    setText("genericResultSub", `Finished ${relativeTime(task.updated_at || task.created_at)}.`);
    const result = task.result || detail.run_receipt || {};
    if (result && Object.keys(result).length) {
      body.append(create("pre", JSON.stringify(result, null, 2), "output"));
    } else {
      body.append(create("p", "No result payload was recorded for this task.", "muted"));
    }
  } catch (error) {
    showError("genericResultBody", error.message);
  }
}

// --- Add Project Modal ---

function openAddProjectModal() {
  showError("addProjectError", "");
  el("addProjectForm").reset();
  el("addProjectIdHint").textContent = "letters, numbers, . _ -";
  el("addProjectPathHint").textContent = "Absolute path to an existing local folder (no symlinks).";
  el("addProjectModalBackdrop").hidden = false;
  el("addProjectId").focus();
}

function closeAddProjectModal() {
  el("addProjectModalBackdrop").hidden = true;
}

async function pickFolderForAddProject() {
  if (typeof window.showDirectoryPicker === "function") {
    try {
      const handle = await window.showDirectoryPicker();
      if (handle && handle.name && !el("addProjectPath").value.trim()) {
        el("addProjectPathHint").textContent = `Selected folder "${handle.name}". Browsers hide full local paths for privacy — type or paste the full absolute path.`;
      }
      if (handle && handle.name && !el("addProjectId").value.trim()) {
        const suggested = handle.name.replace(/[^A-Za-z0-9_.-]/g, "-").slice(0, 64);
        if (suggested) el("addProjectId").value = suggested;
      }
    } catch (_err) {
      // User cancelled picker.
    }
  } else {
    el("addProjectPathHint").textContent = "Folder picker is unavailable in this browser — enter the full absolute path above.";
  }
}

async function submitAddProject(event) {
  event.preventDefault();
  const id = el("addProjectId").value.trim();
  const path = el("addProjectPath").value.trim();
  const description = el("addProjectDesc").value.trim();
  if (!/^[A-Za-z0-9_.-]{1,64}$/.test(id)) {
    showError("addProjectError", "Use 1–64 characters: letters, numbers, . _ -");
    return;
  }
  const btn = el("addProjectSubmitBtn");
  btn.disabled = true;
  showError("addProjectError", "");
  try {
    const created = await postJSON("/workspaces", {id, path, description});
    closeAddProjectModal();
    const wsData = await getJSON("/workspaces");
    if (wsData && Array.isArray(wsData.workspaces)) {
      renderWorkspaceSelect(wsData.workspaces);
    }
    setSelectedWorkspace(created.id, {refresh: true});
    if (state.activeView === "home") loadHomeView();
  } catch (error) {
    if (error.status === 409) {
      showError("addProjectError", "That name is already taken.");
    } else {
      showError("addProjectError", error.message);
    }
  } finally {
    btn.disabled = false;
  }
}

// --- Settings Read-Only Stub ---

async function loadSettingsView() {
  const errors = [];
  const [agent, providersData, consentsData] = await Promise.all([
    safeGet("/agent/status", errors),
    safeGet("/providers", errors),
    safeGet("/consents", errors),
  ]);
  if (agent) state.agentStatus = agent;
  if (providersData && Array.isArray(providersData.providers)) state.providers = providersData.providers;
  renderStatusCards();

  setText(
    "settingsLocalModel",
    agent && agent.connected ? (agent.model || "Local model") : "Offline"
  );
  setText("settingsLocalMode", agent && agent.mode ? agent.mode : "—");
  setText("settingsProviderCount", String(state.providers.length));

  const consentsEl = el("settingsConsentsList");
  clear(consentsEl);
  const consents = consentsData && Array.isArray(consentsData.consents) ? consentsData.consents : [];
  if (!consents.length) {
    consentsEl.append(create("p", "None yet", "meta"));
  } else {
    consents.forEach(item => {
      const row = create("div", "", "kv-row");
      row.append(
        create("span", `${item.provider_id} · ${item.data_class}`),
        pill(item.granted ? "ok" : "rejected"),
      );
      consentsEl.append(row);
    });
  }
}

// ---------------------------------------------------------------------------
// Projects Dashboard and Project Health Report Viewer (Phase 11B.1)
// ---------------------------------------------------------------------------

function renderProjectsWorkspaceGrid() {
  const grid = el("projectsWorkspaceGrid");
  clear(grid);
  setText("workspaceCountMeta", `${state.workspaces.length} configured`);
  if (!state.workspaces.length) {
    const empty = create("div", "", "notice");
    empty.append(document.createTextNode(
      "No workspaces are configured. Add entries to workspaces.toml (or set AEGIS_WORKSPACES_FILE) to manage projects."
    ));
    grid.append(empty);
    el("activeProjectContainer").hidden = true;
    return;
  }
  state.workspaces.forEach(item => {
    const ov = state.workspaceOverviews[item.id];
    const card = create("button", "", `ws-card ${item.id === state.selectedWorkspace ? "selected" : ""}`.trim());
    card.type = "button";
    const head = create("div", "", "ws-card-head");
    head.append(create("span", item.id, "ws-card-title"));
    const healthStatus = ov && ov.latest_project_health
      ? (ov.latest_project_health.overall_status || ov.latest_project_health.status)
      : "no scan";
    head.append(pill(healthStatus));
    card.append(head);
    card.append(create("div", item.description || "Configured local workspace", "meta"));
    if (ov) {
      const stats = create("div", "", "detail-line");
      appendDetail(stats, "Tasks", ov.task_counts.total);
      appendDetail(stats, "Pending", ov.pending_approval_count);
      appendDetail(stats, "Last", shortTime(ov.last_activity_at));
      card.append(stats);
    }
    card.addEventListener("click", () => {
      setSelectedWorkspace(item.id, {refresh: false});
      renderProjectsWorkspaceGrid();
      loadActiveProjectOverview();
    });
    grid.append(card);
  });
}

function renderActiveProjectOverview(overview) {
  const container = el("activeProjectContainer");
  if (!overview) {
    container.hidden = true;
    return;
  }
  container.hidden = false;
  setText("projMetricId", overview.workspace_id);
  setText("projMetricDesc", overview.description || "Configured workspace");

  const lh = overview.latest_project_health;
  setText("projMetricHealth", lh ? (lh.overall_status || lh.status) : "No scan");
  setText(
    "projMetricHealthMeta",
    lh
      ? (lh.has_report ? `${lh.filename} · ${lh.verified ? "SHA-256 verified" : "report found"}` : `Task status: ${lh.status}`)
      : "Run Project Health to inspect"
  );
  setText("projMetricApprovals", overview.pending_approval_count);
  setText("projMetricActivity", shortTime(overview.last_activity_at));
  const counts = overview.task_counts || {};
  setText("projMetricTaskCounts", `${counts.total || 0} total · ${counts.completed || 0} completed · ${counts.failed || 0} failed`);

  const banner = el("projHealthBanner");
  clear(banner);
  if (!lh) {
    banner.append(create("p", "No Project Health scan has been run for this workspace yet. Starting a scan runs read-only checks and proposes writing the report; nothing is written until you approve and execute it.", "muted"));
  } else {
    const line = create("div", "", "detail-line");
    appendDetail(line, "Latest scan task", lh.task_id);
    appendDetail(line, "Task status", lh.status);
    appendDetail(line, "Tests executed", lh.tests_executed ? "Yes" : "No (detection only)");
    appendDetail(line, "Model used", lh.model_used ? "Yes (unverified summary)" : "No (deterministic)");
    banner.append(line);
    if (lh.report_error) {
      banner.append(create("div", `Report warning: ${lh.report_error}`, "error"));
    } else if (lh.status === "awaiting_approval") {
      const note = create("div", "Report writing requires your explicit approval and execution in Tasks & Approvals.", "notice");
      banner.append(note);
    }
    const actionRow = create("div", "", "actions");
    const openTaskBtn = create("button", "Inspect latest health task", "ghost");
    openTaskBtn.type = "button";
    openTaskBtn.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(lh.task_id);
    });
    actionRow.append(openTaskBtn);
    if (lh.has_report) {
      const loadBtn = create("button", "Open verified report", "primary");
      loadBtn.type = "button";
      loadBtn.addEventListener("click", () => loadProjectReport(lh.task_id));
      actionRow.append(loadBtn);
    }
    banner.append(actionRow);
  }

  el("viewLatestReportBtn").disabled = !(lh && lh.has_report);

  const recentEl = el("projRecentTasks");
  clear(recentEl);
  (overview.recent_tasks || []).forEach(task => {
    const row = create("div", "", "list-row");
    const btn = create("button", `${task.kind} · ${task.id.slice(0, 8)}`, "ghost");
    btn.type = "button";
    btn.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(task.id);
    });
    const right = create("div", "", "actions");
    right.append(create("span", shortTime(task.updated_at || task.created_at), "meta"), pill(task.status));
    row.append(btn, right);
    recentEl.append(row);
  });

  const approvalsEl = el("projPendingApprovals");
  clear(approvalsEl);
  (overview.pending_approvals || []).forEach(item => {
    const row = create("div", "", "list-row");
    const btn = create("button", item.summary || item.proposal_id, "ghost");
    btn.type = "button";
    btn.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(item.task_id);
    });
    row.append(btn, pill(item.status));
    approvalsEl.append(row);
  });
}

function renderProjectReport(payload) {
  const section = el("projReportSection");
  const badge = el("projReportBadge");
  const viewer = el("projReportViewer");
  clear(badge);
  clear(viewer);
  if (!payload || !payload.report) {
    section.hidden = true;
    return;
  }
  section.hidden = false;
  badge.append(pill(payload.overall_status || "unknown"));

  const report = payload.report;
  const prov = create("div", "", "provenance-bar");
  prov.append(
    pill(payload.verified ? "SHA-256 verified" : "hash unrecorded"),
    create("span", `File: ${payload.filename}`, "meta mono"),
    create("span", `Generated: ${shortTime(report.generated_at)}`, "meta"),
    create("span", `Workspace: ${report.workspace_id || payload.workspace_id}`, "meta"),
    create("span", `Tests executed: ${report.tests_executed ? "Yes" : "No (discovery only)"}`, "meta"),
    create("span", `Model used: ${report.model_used ? "Yes (unverified summary)" : "No (deterministic)"}`, "meta")
  );
  if (Array.isArray(report.providers) && report.providers.length) {
    prov.append(create("span", `Providers: ${report.providers.join(", ")}`, "meta"));
  }
  viewer.append(prov);

  if (report.model_summary) {
    const summaryBox = create("div", report.model_summary, "notice");
    viewer.append(summaryBox);
  }

  const findings = Array.isArray(report.findings) ? report.findings : [];
  if (!findings.length) {
    viewer.append(create("p", "No scanner findings recorded in report.", "muted"));
    return;
  }
  const grid = create("div", "", "check-grid");
  findings.forEach(item => {
    const card = create("article", "", "check-card");
    const head = create("div", "", "check-head");
    head.append(create("h3", SCANNER_LABELS[item.check] || item.check || "Check"), pill(item.status));
    card.append(head);
    card.append(create("p", item.message || "—", "meta"));
    const ev = item.evidence || {};
    const warnCount = (Array.isArray(ev.walk_warnings) ? ev.walk_warnings.length : 0)
      + (Array.isArray(ev.scan_warnings) ? ev.scan_warnings.length : 0);
    if (warnCount > 0) {
      card.append(create("div", `${warnCount} warning(s) recorded`, "meta"));
    }
    const details = create("details", "", "check-details");
    details.append(create("summary", "Inspect evidence & warnings"));
    details.append(create("pre", JSON.stringify(ev, null, 2)));
    card.append(details);
    grid.append(card);
  });
  viewer.append(grid);
}

async function loadProjectReport(taskId) {
  showError("projectsError", "");
  try {
    const payload = await getJSON(`/tasks/${encodeURIComponent(taskId)}/report`);
    state.activeReport = payload;
    renderProjectReport(payload);
    el("projReportSection").scrollIntoView({behavior: "smooth", block: "nearest"});
  } catch (error) {
    el("projReportSection").hidden = true;
    showError("projectsError", error.message);
  }
}

async function loadActiveProjectOverview() {
  if (!state.selectedWorkspace) {
    el("activeProjectContainer").hidden = true;
    return;
  }
  try {
    const overview = await getJSON(`/workspaces/${encodeURIComponent(state.selectedWorkspace)}/overview`);
    state.workspaceOverviews[state.selectedWorkspace] = overview;
    renderProjectsWorkspaceGrid();
    renderActiveProjectOverview(overview);
    el("projReportSection").hidden = true;
  } catch (error) {
    showError("projectsError", error.message);
  }
}

async function loadProjectsView() {
  showError("projectsError", "");
  try {
    const data = await getJSON("/workspaces");
    const workspaces = data && Array.isArray(data.workspaces) ? data.workspaces : [];
    renderWorkspaceSelect(workspaces);
    if (workspaces.length) {
      await Promise.all(workspaces.map(async item => {
        try {
          state.workspaceOverviews[item.id] = await getJSON(`/workspaces/${encodeURIComponent(item.id)}/overview`);
        } catch (_err) {
          // Leave individual card empty if one workspace overview fails.
        }
      }));
    }
    renderProjectsWorkspaceGrid();
    if (state.selectedWorkspace && state.workspaceOverviews[state.selectedWorkspace]) {
      renderActiveProjectOverview(state.workspaceOverviews[state.selectedWorkspace]);
    } else {
      el("activeProjectContainer").hidden = true;
    }
  } catch (error) {
    showError("projectsError", error.message);
  }
}

async function startProjectHealthScan() {
  if (!state.selectedWorkspace) {
    showError("projectsError", "Select a configured workspace first.");
    return;
  }
  const btn = el("runProjectHealth");
  btn.disabled = true;
  showError("projectsError", "");
  try {
    const modelSummary = Boolean(el("healthModelSummary").checked);
    const created = await postJSON("/tasks", {
      kind: "project_health",
      workspace_id: state.selectedWorkspace,
      inputs: {model_summary: modelSummary},
    });
    await loadActiveProjectOverview();
    const banner = el("projHealthBanner");
    const notice = create(
      "div",
      `Created task ${created.task_id} (${created.status}). Proposal ${created.proposal ? created.proposal.proposal_id : "pending"} awaits your approval before the report is written.`,
      "notice"
    );
    banner.prepend(notice);
    const approveLink = create("button", "Review & approve proposal", "primary");
    approveLink.type = "button";
    approveLink.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(created.task_id);
    });
    banner.append(approveLink);
  } catch (error) {
    showError("projectsError", error.message);
  } finally {
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Coding Workspace: Repo overview, Explorer, Assistant, Analysis, Plan (11B.2)
// ---------------------------------------------------------------------------

function switchCodingTab(tab) {
  state.codingTab = tab;
  document.querySelectorAll("[data-coding-tab]").forEach(btn => {
    const active = btn.dataset.codingTab === tab;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  for (const name of ["explorer", "assistant", "analysis", "plan", "patch"]) {
    const panel = el(`coding-tab-${name}`);
    if (panel) panel.hidden = name !== tab;
  }
}

function formatBytes(value) {
  if (value == null) return "";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`;
  return `${(value / (1024 * 1024)).toFixed(2)} MiB`;
}

function renderRepoOverview(repo) {
  const badge = el("repoStatusBadge");
  const body = el("repoOverviewBody");
  clear(badge);
  clear(body);
  if (!repo) {
    body.append(create("p", "Repository metadata unavailable.", "muted"));
    return;
  }
  if (!repo.is_repo) {
    badge.append(pill("not a git repo"));
    body.append(create("div", repo.warning || "Workspace is not a Git repository.", "notice"));
    const line = create("div", "", "detail-line");
    appendDetail(line, "Workspace", repo.workspace_id);
    appendDetail(line, "Path", repo.path);
    body.append(line);
    return;
  }
  badge.append(pill(repo.dirty ? "warning" : "ok"));
  const meta = create("div", "", "detail-line");
  appendDetail(meta, "Workspace", repo.workspace_id);
  appendDetail(meta, "Branch", repo.branch || "detached");
  appendDetail(meta, "HEAD", repo.head ? repo.head.slice(0, 12) : "—");
  appendDetail(meta, "Working tree", repo.dirty ? "Modified / untracked changes" : "Clean");
  appendDetail(meta, "Path", repo.path);
  body.append(meta);

  const listsGrid = create("div", "", "repo-meta-grid");
  const makeGroup = (title, items) => {
    const box = create("div", "", "check-card");
    box.append(create("h3", `${title} (${items.length})`));
    if (!items.length) {
      box.append(create("span", "None", "meta"));
    } else {
      const list = create("div", "", "meta mono");
      list.textContent = items.slice(0, 12).join("\n") + (items.length > 12 ? `\n… +${items.length - 12} more` : "");
      list.style.whiteSpace = "pre-wrap";
      box.append(list);
    }
    return box;
  };
  listsGrid.append(
    makeGroup("Modified", repo.modified || []),
    makeGroup("Staged", repo.staged || []),
    makeGroup("Untracked", repo.untracked || []),
    makeGroup("Recent commits", repo.log5 || []),
  );
  body.append(listsGrid);
  if (repo.status_truncated) {
    body.append(create("p", "Git status output was truncated for bounded display.", "meta"));
  }
}

function renderExplorer(listing) {
  const listEl = el("explorerList");
  clear(listEl);
  state.explorerPath = listing.path || "";
  state.explorerParent = listing.parent;
  setText("explorerPathMeta", listing.path ? `/${listing.path}` : "/");
  el("explorerUpBtn").disabled = listing.parent === null || listing.parent === undefined;
  const entries = Array.isArray(listing.entries) ? listing.entries : [];
  if (!entries.length) {
    listEl.append(create("p", "Directory is empty (or contains only skipped/excluded entries).", "meta"));
  }
  entries.forEach(entry => {
    const isFile = entry.kind === "file";
    const isSelected = state.activeFile && state.activeFile.path === entry.path;
    const btn = create("button", "", `explorer-item ${isSelected ? "selected" : ""}`.trim());
    btn.type = "button";
    const left = create("span", isFile ? entry.name : `${entry.name}/`, isFile ? "mono" : "mono");
    const right = create("span", isFile ? formatBytes(entry.bytes) : "dir", "meta");
    btn.append(left, right);
    btn.addEventListener("click", () => {
      if (isFile) {
        loadWorkspaceFile(entry.path);
      } else {
        loadWorkspaceDir(entry.path);
      }
    });
    listEl.append(btn);
  });
  const notes = [];
  if (listing.excluded_count) notes.push(`${listing.excluded_count} sensitive/linked item(s) excluded`);
  if (listing.truncated) notes.push("Listing truncated at 200 items");
  setText("explorerExcludedMeta", notes.join(" · "));
}

function renderCodeViewer(fileData) {
  state.activeFile = fileData || null;
  const hasFile = Boolean(fileData && fileData.path);
  ["viewerAskBtn", "viewerAnalyzeBtn", "viewerPlanBtn", "viewerPatchBtn"].forEach(id => {
    el(id).disabled = !hasFile;
  });
  if (!hasFile) {
    setText("viewerFilename", "File viewer");
    setText("viewerMeta", "Select a file from the explorer.");
    setText("codeViewer", "No file selected.");
    return;
  }
  setText("viewerFilename", fileData.path);
  const metaParts = [
    `${formatBytes(fileData.bytes)}`,
    `${fileData.lines} lines`,
    fileData.sha256 ? `sha256: ${fileData.sha256.slice(0, 16)}…` : "sha256: unavailable",
  ];
  if (fileData.truncated) metaParts.push("TRUNCATED VIEW");
  setText("viewerMeta", metaParts.join(" · "));
  const numbered = String(fileData.content || "")
    .split("\n")
    .map((line, idx) => `${String(idx + 1).padStart(4, " ")} | ${line}`)
    .join("\n");
  setText("codeViewer", numbered);
}

async function loadWorkspaceDir(relPath = "") {
  if (!state.selectedWorkspace) return;
  try {
    const q = relPath ? `?path=${encodeURIComponent(relPath)}` : "";
    const listing = await getJSON(`/workspaces/${encodeURIComponent(state.selectedWorkspace)}/files${q}`);
    renderExplorer(listing);
  } catch (error) {
    showError("codingError", error.message);
  }
}

async function loadWorkspaceFile(relPath) {
  if (!state.selectedWorkspace) return;
  showError("codingError", "");
  try {
    const fileData = await getJSON(
      `/workspaces/${encodeURIComponent(state.selectedWorkspace)}/file?path=${encodeURIComponent(relPath)}`
    );
    renderCodeViewer(fileData);
    await loadWorkspaceDir(state.explorerPath);
  } catch (error) {
    showError("codingError", error.message);
  }
}

async function loadCodingView() {
  showError("codingError", "");
  if (!state.workspaces.length) {
    try {
      const data = await getJSON("/workspaces");
      if (data && Array.isArray(data.workspaces)) renderWorkspaceSelect(data.workspaces);
    } catch (error) {
      showError("codingError", error.message);
      return;
    }
  }
  if (!state.selectedWorkspace) {
    renderRepoOverview(null);
    return;
  }
  state.activeFile = null;
  renderCodeViewer(null);
  try {
    const [repo, listing] = await Promise.all([
      getJSON(`/workspaces/${encodeURIComponent(state.selectedWorkspace)}/repo`),
      getJSON(`/workspaces/${encodeURIComponent(state.selectedWorkspace)}/files`),
    ]);
    renderRepoOverview(repo);
    renderExplorer(listing);
    await refreshPatchTaskList();
  } catch (error) {
    showError("codingError", error.message);
  }
}

async function submitCodingAssist(event) {
  event.preventDefault();
  if (!state.selectedWorkspace) {
    showError("codingError", "Select a configured workspace first.");
    return;
  }
  const btn = el("assistSubmit");
  const target = el("assistResponse");
  btn.disabled = true;
  clear(target);
  target.append(create("p", "Waiting for configured model through Model Gateway…", "meta"));
  try {
    const payload = {
      workspace_id: state.selectedWorkspace,
      prompt: el("assistPrompt").value.trim(),
      mode: el("assistMode").value,
    };
    const pathVal = el("assistFilePath").value.trim();
    if (pathVal) payload.path = pathVal;
    const res = await postJSON("/coding/assist", payload);
    clear(target);
    const prov = create("div", "", "provenance-bar");
    prov.append(
      pill(res.model_used ? "model used" : "no model"),
      create("span", `Provider: ${res.provider_id || "—"} (${res.provider_kind || "—"})`, "meta"),
      create("span", `Model: ${res.model || "—"}`, "meta"),
    );
    if (res.file_context) {
      prov.append(create("span", `File: ${res.file_context.path} (truncated=${res.file_context.truncated})`, "meta mono"));
    }
    target.append(prov);
    target.append(create("div", res.message, "output"));
    setText("assistProviderBadge", `${res.provider_id} · ${res.model}`);
  } catch (error) {
    clear(target);
    target.append(create("div", error.message, "error"));
    setText("assistProviderBadge", "Model unavailable");
  } finally {
    btn.disabled = false;
  }
}

async function submitCodeAnalysis(event) {
  event.preventDefault();
  if (!state.selectedWorkspace) {
    showError("codingError", "Select a configured workspace first.");
    return;
  }
  const btn = el("analysisSubmit");
  const target = el("analysisResult");
  btn.disabled = true;
  clear(target);
  target.append(create("p", "Running deterministic static analysis…", "meta"));
  try {
    const inputs = {
      prompt: el("analysisPrompt").value.trim(),
      use_model: Boolean(el("analysisUseModel").checked),
    };
    const pathVal = el("analysisPath").value.trim();
    if (pathVal) inputs.path = pathVal;
    const traceVal = el("analysisStacktrace").value.trim();
    if (traceVal) inputs.stacktrace = traceVal;
    const res = await postJSON("/tasks", {
      kind: "coding_analysis",
      workspace_id: state.selectedWorkspace,
      inputs,
    });
    clear(target);
    const findings = res.findings || {};
    const prov = create("div", "", "provenance-bar");
    prov.append(
      pill(res.status || "completed"),
      create("span", `Task: ${res.task_id}`, "meta mono"),
      create("span", `Model used: ${res.model_used ? "Yes" : "No (deterministic)"}`, "meta"),
      create("span", `Request hash: ${(findings.request_hash || "").slice(0, 16)}…`, "meta mono"),
    );
    target.append(prov);
    if (res.model_summary) {
      target.append(create("div", res.model_summary, "notice"));
    }
    const cards = create("div", "", "plan-grid");
    const makeStat = (title, value, bodyItems) => {
      const box = create("div", "", "check-card");
      const head = create("div", "", "check-head");
      head.append(create("h3", title), pill(String(value)));
      box.append(head);
      if (bodyItems && bodyItems.length) {
        const ul = create("ul", "", "plan-list");
        bodyItems.slice(0, 20).forEach(item => ul.append(create("li", item, "mono")));
        box.append(ul);
      } else {
        box.append(create("span", "None detected.", "meta"));
      }
      return box;
    };
    const syntaxItems = (findings.syntax_errors || []).map(e => `${e.path}:${e.line} ${e.text}`);
    const suspItems = (findings.suspicious || []).map(s => `${s.path} (${s.pattern})`);
    const fileItems = (findings.files || []).map(f => `${f.path} (${formatBytes(f.bytes)})`);
    cards.append(
      makeStat("Syntax errors", syntaxItems.length, syntaxItems),
      makeStat("Suspicious patterns", suspItems.length, suspItems),
      makeStat("TODO/FIXME count", findings.todo_count || 0, []),
      makeStat("Files scanned", (findings.files || []).length, fileItems),
    );
    if (findings.stacktrace && findings.stacktrace.frames) {
      const exc = findings.stacktrace.exception;
      const frames = findings.stacktrace.frames.map(f => `${f.file}:${f.line} in ${f.function}`);
      cards.append(makeStat(exc ? `Stacktrace: ${exc.type}` : "Stacktrace frames", frames.length, frames));
    }
    target.append(cards);
    const actions = create("div", "", "actions");
    const viewTaskBtn = create("button", "Inspect task & receipt", "ghost");
    viewTaskBtn.type = "button";
    viewTaskBtn.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(res.task_id);
    });
    const toPlanBtn = create("button", "Create implementation plan");
    toPlanBtn.type = "button";
    toPlanBtn.addEventListener("click", () => {
      el("planPath").value = pathVal;
      el("planObjective").value = inputs.prompt || "Fix issues found in static analysis";
      switchCodingTab("plan");
    });
    actions.append(viewTaskBtn, toPlanBtn);
    target.append(actions);
  } catch (error) {
    clear(target);
    target.append(create("div", error.message, "error"));
  } finally {
    btn.disabled = false;
  }
}

function renderImplementationPlan(res) {
  const target = el("planResult");
  clear(target);
  state.activePlan = res;
  const plan = res.plan || {};
  const prov = create("div", "", "provenance-bar");
  prov.append(
    pill(res.model_used ? "model plan" : "no model"),
    create("span", `Provider: ${res.provider_id || "—"}`, "meta"),
    create("span", `Model: ${res.model || "—"}`, "meta"),
    create("span", res.notice || "No files modified.", "meta"),
  );
  target.append(prov);
  const summary = create("div", "", "check-card");
  summary.append(create("h3", "Objective"), create("p", plan.objective || "—", "meta"));
  summary.append(create("h3", "Current understanding"), create("p", plan.current_understanding || "—", "meta"));
  target.append(summary);

  const grid = create("div", "", "plan-grid");
  const addListCard = (title, items) => {
    const box = create("div", "", "check-card");
    box.append(create("h3", title));
    const arr = Array.isArray(items) ? items : [];
    if (!arr.length) {
      box.append(create("span", "None listed.", "meta"));
    } else {
      const ul = create("ul", "", "plan-list");
      arr.forEach(item => ul.append(create("li", String(item))));
      box.append(ul);
    }
    grid.append(box);
  };
  addListCard("Proposed changes", plan.proposed_changes);
  addListCard("Affected files", plan.affected_files);
  addListCard("Implementation steps", plan.steps);
  addListCard("Risks", plan.risks);
  addListCard("Tests required", plan.tests_required);
  addListCard("Verification criteria", plan.verification_criteria);
  target.append(grid);

  const actions = create("div", "", "actions");
  const acceptBtn = create("button", "Accept plan & open patch editor", "primary");
  acceptBtn.type = "button";
  acceptBtn.addEventListener("click", () => {
    const firstFile = Array.isArray(plan.affected_files) && plan.affected_files[0]
      ? plan.affected_files[0]
      : (el("planPath").value.trim() || "");
    if (firstFile && el("patchPath")) el("patchPath").value = firstFile;
    if (plan.objective && el("patchReason")) el("patchReason").value = plan.objective.slice(0, 500);
    switchCodingTab("patch");
    if (firstFile && typeof loadFileIntoPatchEditor === "function") loadFileIntoPatchEditor(firstFile);
  });
  actions.append(acceptBtn);
  target.append(actions);
}

async function submitCodingPlan(event) {
  event.preventDefault();
  if (!state.selectedWorkspace) {
    showError("codingError", "Select a configured workspace first.");
    return;
  }
  const btn = el("planSubmit");
  const target = el("planResult");
  btn.disabled = true;
  clear(target);
  target.append(create("p", "Generating read-only implementation plan via Model Gateway…", "meta"));
  try {
    const payload = {
      workspace_id: state.selectedWorkspace,
      objective: el("planObjective").value.trim(),
      mode: el("planMode").value,
    };
    const pathVal = el("planPath").value.trim();
    if (pathVal) payload.path = pathVal;
    const res = await postJSON("/coding/plan", payload);
    renderImplementationPlan(res);
  } catch (error) {
    clear(target);
    target.append(create("div", error.message, "error"));
  } finally {
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Controlled Patch Proposal, Review, Approval, Execution & Verification (11B.3)
// ---------------------------------------------------------------------------

function renderDiffBox(diffText) {
  const box = create("div", "", "diff-box");
  if (!diffText) {
    box.append(create("div", "No textual differences (file content is unchanged).", "diff-line meta"));
    return box;
  }
  const lines = String(diffText).split("\n");
  lines.forEach(line => {
    let cls = "diff-line";
    if (line.startsWith("@@")) cls += " diff-hunk";
    else if (line.startsWith("+") && !line.startsWith("+++")) cls += " diff-add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls += " diff-del";
    box.append(create("div", line === "" ? " " : line, cls));
  });
  return box;
}

function renderPatchPreviewBlock(preview) {
  const wrap = create("div", "", "check-card");
  const head = create("div", "", "check-head");
  head.append(create("strong", preview.path || "patch", "mono"));
  const badges = create("div", "", "actions");
  if (preview.syntax_ok === true) badges.append(pill("syntax ok"));
  if (preview.syntax_ok === false) badges.append(pill("error"));
  if (preview.old_sha256_matches === true) badges.append(pill("sha256 matches"));
  if (preview.old_sha256_matches === false) badges.append(pill("warning"));
  head.append(badges);
  wrap.append(head);

  const meta = create("div", "", "detail-line");
  appendDetail(meta, "Expected old SHA-256", preview.expected_old_sha256 || preview.old_sha256 || "—");
  appendDetail(meta, "New SHA-256", preview.new_sha256 || "—");
  appendDetail(meta, "Bytes", `${preview.old_bytes ?? "—"} → ${preview.new_bytes ?? "—"}`);
  wrap.append(meta);
  if (preview.old_sha256_matches === false) {
    wrap.append(create("div", "Target file SHA-256 has changed on disk since this proposal was created. Execution will be blocked.", "error"));
  }
  if (preview.syntax_error) {
    wrap.append(create("div", preview.syntax_error, "error"));
  }
  wrap.append(renderDiffBox(preview.diff));
  return wrap;
}

async function loadFileIntoPatchEditor(relPath) {
  if (!state.selectedWorkspace) {
    showError("patchError", "Select a configured workspace first.");
    return;
  }
  const targetPath = (relPath || el("patchPath").value).trim();
  if (!targetPath) {
    showError("patchError", "Enter a relative workspace file path.");
    return;
  }
  showError("patchError", "");
  try {
    const fileData = await getJSON(
      `/workspaces/${encodeURIComponent(state.selectedWorkspace)}/file?path=${encodeURIComponent(targetPath)}`
    );
    if (fileData.truncated) {
      showError("patchError", "File exceeds the 256 KiB inline viewer limit and cannot be safely edited here.");
      return;
    }
    el("patchPath").value = fileData.path;
    el("patchEditor").value = fileData.content;
    setText("patchExpectedSha", fileData.sha256 || "—");
    setText("patchLoadedBytes", formatBytes(fileData.bytes));
    state.activePatchPreview = {
      path: fileData.path,
      expected_old_sha256: fileData.sha256,
    };
    clear(el("patchPreviewResult"));
  } catch (error) {
    showError("patchError", error.message);
  }
}

async function previewCodingPatch() {
  if (!state.selectedWorkspace) {
    showError("patchError", "Select a configured workspace first.");
    return;
  }
  const path = el("patchPath").value.trim();
  const newContent = el("patchEditor").value;
  if (!path) {
    showError("patchError", "Load or enter a target file path first.");
    return;
  }
  showError("patchError", "");
  const btn = el("patchPreviewBtn");
  btn.disabled = true;
  try {
    const preview = await postJSON("/coding/patch/preview", {
      workspace_id: state.selectedWorkspace,
      path,
      new_content: newContent,
    });
    setText("patchExpectedSha", preview.old_sha256);
    setText("patchLoadedBytes", formatBytes(preview.old_bytes));
    state.activePatchPreview = {
      path: preview.path,
      expected_old_sha256: preview.old_sha256,
    };
    const target = el("patchPreviewResult");
    clear(target);
    target.append(renderPatchPreviewBlock({
      ...preview,
      expected_old_sha256: preview.old_sha256,
      old_sha256_matches: true,
    }));
  } catch (error) {
    showError("patchError", error.message);
  } finally {
    btn.disabled = false;
  }
}

async function createPatchProposal() {
  if (!state.selectedWorkspace) {
    showError("patchError", "Select a configured workspace first.");
    return;
  }
  const path = el("patchPath").value.trim();
  const newContent = el("patchEditor").value;
  const reason = el("patchReason").value.trim();
  const expectedSha = el("patchExpectedSha").textContent.trim();
  if (!path) {
    showError("patchError", "Enter a target file path.");
    return;
  }
  if (!/^[0-9a-f]{64}$/i.test(expectedSha)) {
    showError("patchError", "Load the file or preview the diff first to capture its expected old SHA-256.");
    return;
  }
  showError("patchError", "");
  const btn = el("patchProposeBtn");
  btn.disabled = true;
  try {
    const created = await postJSON("/tasks", {
      kind: "coding_patch",
      workspace_id: state.selectedWorkspace,
      inputs: {
        path,
        new_content: newContent,
        expected_old_sha256: expectedSha,
        reason,
      },
    });
    clear(el("patchPreviewResult"));
    el("patchPreviewResult").append(create(
      "div",
      `Proposal created (task ${created.task_id}, proposal ${created.proposal.proposal_id}). No repository file has been modified yet.`,
      "notice"
    ));
    await refreshPatchTaskList();
    await loadPatchLifecycleTask(created.task_id);
  } catch (error) {
    showError("patchError", error.message);
  } finally {
    btn.disabled = false;
  }
}

function renderPatchLifecycle(detail) {
  const panel = el("patchLifecyclePanel");
  const refreshBtn = el("patchRefreshLifecycleBtn");
  clear(panel);
  if (!detail || !detail.task) {
    refreshBtn.hidden = true;
    panel.append(create("p", "Create a patch proposal or select a recent coding_patch task below.", "muted"));
    return;
  }
  refreshBtn.hidden = false;
  const task = detail.task;
  const proposals = Array.isArray(detail.proposals) ? detail.proposals : [];
  const proposal = proposals[0] || null;
  const applyStep = (detail.steps || []).find(s => s.step_id === "apply_patch");

  // Clear lifecycle stage indicators
  const stages = create("div", "", "provenance-bar");
  stages.append(pill(proposal ? "proposed" : "pending"));
  if (proposal && proposal.status === "rejected") {
    stages.append(pill("rejected"));
  } else if (proposal && proposal.status === "approved") {
    stages.append(pill("approved"));
  } else if (proposal && proposal.status === "consumed") {
    stages.append(pill("approved"), pill("executed"));
  }
  if (applyStep && applyStep.status === "verified") {
    stages.append(pill("verified"));
  } else if (applyStep && applyStep.status === "failed") {
    stages.append(pill("verification failed"));
  }
  stages.append(create("span", `Task: ${task.id} (${task.status})`, "meta mono"));
  panel.append(stages);

  if (proposal) {
    const info = create("div", "", "detail-line");
    appendDetail(info, "Proposal ID", proposal.id);
    appendDetail(info, "Status", proposal.status);
    appendDetail(info, "Expires", shortTime(proposal.expires_at));
    appendDetail(info, "Action hash", proposal.action_hash ? proposal.action_hash.slice(0, 20) + "…" : "—");
    panel.append(info);
    if (proposal.patch_preview) {
      panel.append(renderPatchPreviewBlock(proposal.patch_preview));
    }
    const actions = create("div", "", "actions");
    const approveBtn = create("button", "Approve patch");
    const rejectBtn = create("button", "Reject patch", "danger");
    const execBtn = create("button", "Execute approved patch", "primary");
    const openTaskBtn = create("button", "Open full task", "ghost");
    approveBtn.disabled = proposal.status !== "pending";
    rejectBtn.disabled = proposal.status !== "pending";
    execBtn.disabled = proposal.status !== "approved";
    const cancelActiveBtn = create("button", "Cancel task", "danger");
    cancelActiveBtn.hidden = !["pending", "running", "awaiting_approval", "paused", "paused_unknown"].includes(task.status);
    cancelActiveBtn.addEventListener("click", async () => {
      cancelActiveBtn.disabled = true;
      showError("patchError", "");
      try {
        await postJSON(`/tasks/${encodeURIComponent(task.id)}/cancel`, {});
        await loadPatchLifecycleTask(task.id);
        await refreshPatchTaskList();
      } catch (error) {
        showError("patchError", error.message);
        cancelActiveBtn.disabled = false;
      }
    });
    const runAction = async (action, btn) => {
      btn.disabled = true;
      showError("patchError", "");
      try {
        if (action === "approve") await postJSON(`/proposals/${encodeURIComponent(proposal.id)}/approve`, {confirm_destructive: false});
        if (action === "reject") await postJSON(`/proposals/${encodeURIComponent(proposal.id)}/reject`, {});
        if (action === "execute") await postJSON(`/proposals/${encodeURIComponent(proposal.id)}/execute`, {});
        await loadPatchLifecycleTask(task.id);
        await refreshPatchTaskList();
        if (action === "execute") {
          const repo = await getJSON(`/workspaces/${encodeURIComponent(state.selectedWorkspace)}/repo`);
          renderRepoOverview(repo);
        }
      } catch (error) {
        showError("patchError", error.message);
        await loadPatchLifecycleTask(task.id);
      }
    };
    approveBtn.addEventListener("click", () => runAction("approve", approveBtn));
    rejectBtn.addEventListener("click", () => runAction("reject", rejectBtn));
    execBtn.addEventListener("click", () => runAction("execute", execBtn));
    openTaskBtn.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(task.id);
    });
    actions.append(approveBtn, rejectBtn, execBtn, cancelActiveBtn, openTaskBtn);
    panel.append(actions);
  }

  if (applyStep && applyStep.verification) {
    const vBox = create("div", "", "check-card");
    vBox.append(create("h3", "Verification result"), create("pre", JSON.stringify(applyStep.verification, null, 2), "output"));
    panel.append(vBox);
  }
  const receipt = (task.result && task.result.run_receipt) || detail.run_receipt;
  if (receipt && Object.keys(receipt).length) {
    const rBox = create("div", "", "check-card");
    rBox.append(create("h3", "Execution receipt"), create("pre", JSON.stringify(receipt, null, 2), "output"));
    panel.append(rBox);
  }
}

async function loadPatchLifecycleTask(taskId) {
  state.activePatchTaskId = taskId;
  try {
    const detail = await getJSON(`/tasks/${encodeURIComponent(taskId)}`);
    renderPatchLifecycle(detail);
  } catch (error) {
    showError("patchError", error.message);
  }
}

async function refreshPatchTaskList() {
  const listEl = el("patchTaskList");
  clear(listEl);
  if (!state.selectedWorkspace) return;
  try {
    const data = await getJSON("/tasks");
    const tasks = (data && Array.isArray(data.tasks) ? data.tasks : [])
      .filter(t => t.kind === "coding_patch" && (t.workspace_id || "default") === state.selectedWorkspace)
      .slice(0, 15);
    tasks.forEach(task => {
      const row = create("div", "", "list-row");
      const btn = create("button", `coding_patch · ${task.id.slice(0, 8)}`, "ghost");
      btn.type = "button";
      btn.addEventListener("click", () => loadPatchLifecycleTask(task.id));
      const right = create("div", "", "actions");
      right.append(create("span", shortTime(task.updated_at || task.created_at), "meta"), pill(task.status));
      row.append(btn, right);
      listEl.append(row);
    });
  } catch (error) {
    showError("patchError", error.message);
  }
}

// ---------------------------------------------------------------------------
// Chat and legacy read-only Studio
// ---------------------------------------------------------------------------

function displayChat(label, text) {
  const entry = create("div", "", `chat-entry ${label === "You" ? "mine" : ""}`.trim());
  entry.append(create("span", label, "chat-label"), document.createTextNode(String(text)));
  el("chatLog").append(entry);
  el("chatLog").scrollTop = el("chatLog").scrollHeight;
  return entry;
}

function clearChat() {
  state.chatHistory = [];
  clear(el("chatLog"));
  el("chatPrompt").value = "";
  displayChat("AEGIS", "How can I help? Ask for an explanation or a draft. Type /help for capabilities.");
}

async function submitChat(event) {
  event.preventDefault();
  const form = el("chatCompose");
  const send = form.querySelector("button[type=submit]");
  const prompt = el("chatPrompt").value.trim();
  if (!prompt || send.disabled) return;
  send.disabled = true;
  el("chatPrompt").disabled = true;
  el("chatPrompt").value = "";
  displayChat("You", prompt);
  const pending = displayChat("AEGIS", "Waiting for a reply…");
  try {
    const result = await postJSON("/chat", {prompt, history: state.chatHistory});
    if (result.kind === "proposal" && result.proposal) {
      const entry = displayChat("Proposal — your approval needed", result.proposal.summary);
      const btn = create("button", "Approve", "primary");
      btn.type = "button";
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const pr = result.proposal;
          let done;
          if (pr.type === "memory_remember") done = await postJSON("/memory/remember", {text: pr.text});
          else if (pr.type === "web_search") done = await postJSON("/assistant/search", {query: pr.query});
          else if (pr.type === "reminder_add") { done = await postJSON("/assistant/reminders", {text: pr.text, due_at: pr.due_at}); loadReminders(); }
          else if (pr.type === "file_explain") done = await postJSON("/assistant/file/explain", {path: pr.path});
          else if (pr.type === "email_read") done = await postJSON("/assistant/email/read", {});
          else if (pr.type === "calendar_read") done = await postJSON("/assistant/calendar/read", {});
          else if (pr.type === "file_edit") {
            const prev = await postJSON("/assistant/file/edit/preview", {path: pr.path, old: pr.old, new: pr.new});
            const e2 = displayChat("Diff — confirm to apply", prev.diff || "(no changes)");
            const confirm = create("button", "Confirm apply", "primary");
            confirm.type = "button";
            confirm.addEventListener("click", async () => {
              confirm.disabled = true;
              try {
                const applied = await postJSON("/assistant/file/edit/apply",
                  {path: pr.path, old: pr.old, new: pr.new, sha256_before: prev.sha256_before});
                displayChat("AEGIS", applied.message);
              } catch (e) { displayChat("Unavailable", e.message); }
            });
            e2.append(document.createElement("br"), confirm);
            return;
          }
          else done = await postJSON("/chat/project-health", {});
          displayChat("AEGIS", done.message || "Done.");
          speakText(done.message || "");
        } catch (e) { displayChat("Unavailable", e.message); }
      });
      entry.append(document.createElement("br"), btn);
    } else {
      displayChat(result.kind === "model" ? "Model · unverified text" : "Capabilities", result.message);
      speakText(result.message);
    }
    state.chatHistory.push({prompt, message: result.message});
    if (state.chatHistory.length > 2) state.chatHistory.shift();
  } catch (error) {
    displayChat("Unavailable", error.message);
  } finally {
    pending.remove();
    el("chatPrompt").disabled = false;
    send.disabled = false;
    el("chatPrompt").focus();
  }
}

async function readPdf(event) {
  event.preventDefault();
  const form = el("reader");
  const button = form.querySelector("button[type=submit]");
  const output = el("extracted");
  if (button.disabled) return;
  button.disabled = true;
  output.textContent = "Reading locally…";
  try {
    const result = await postJSON("/studio/read", {filename: el("filename").value.trim()});
    output.textContent = [result.notice, result.text].filter(Boolean).join("\n\n");
  } catch (error) {
    output.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}


// Voice (browser Web Speech API: free, no key; Chrome/Edge best) + reminders
function speakText(text) {
  const toggle = el("speakToggle");
  if (!toggle || !toggle.checked || !window.speechSynthesis || !text) return;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(String(text).slice(0, 500)));
}
function startVoice() {
  const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Rec) { displayChat("AEGIS", "Voice input is not supported in this browser. Try Chrome or Edge."); return; }
  const rec = new Rec();
  rec.lang = "en-IN";
  rec.interimResults = false;
  rec.onresult = (event) => {
    el("chatPrompt").value = event.results[0][0].transcript;
    el("chatCompose").requestSubmit();
  };
  rec.onerror = (event) => displayChat("AEGIS", "Voice error: " + event.error);
  rec.start();
  displayChat("AEGIS", "Listening… speak now.");
}
async function loadReminders() {
  const box = el("remindersList");
  if (!box) return;
  try {
    const data = await getJSON("/assistant/reminders");
    clear(box);
    if (!data.reminders.length) {
      box.append(create("p", 'No reminders yet. Say "remind me tomorrow 9am to ..." in chat.', "meta"));
      return;
    }
    data.reminders.forEach(r => {
      const row = create("div", "", "list-row");
      const due = new Date(r.due_at);
      const label = (due <= new Date() ? "⏰ DUE " : "") + due.toLocaleString() + " — " + r.text;
      row.append(create("span", label));
      const doneBtn = create("button", "Done", "ghost");
      doneBtn.type = "button";
      doneBtn.addEventListener("click", async () => {
        await postJSON(`/assistant/reminders/${r.id}/done`, {});
        loadReminders();
      });
      row.append(doneBtn);
      box.append(row);
    });
    if (data.due && data.due.length) {
      displayChat("⏰ Reminder", data.due.map(r => r.text).join("; "));
      speakText("Reminder: " + data.due.map(r => r.text).join("; "));
    }
  } catch (_e) { /* reminders panel is best-effort */ }
}
async function loadIntegrations() {
  const box = el("integrationsStatus");
  if (!box) return;
  try {
    const st = await getJSON("/assistant/integrations/status");
    clear(box);
    const line = (name, ok) => box.append(create("div", `${ok ? "✅" : "⚪"} ${name}${ok ? " connected" : " not set up"}`, "kv-row"));
    line("Email (Gmail read-only)", st.email_configured);
    line("Calendar (read-only)", st.calendar_configured);
    line("Telegram bot", st.telegram_configured);
    box.append(create("div", "WhatsApp: " + st.whatsapp, "meta"));
  } catch (_e) { /* best-effort */ }
}

function bindForms() {
  el("chatCompose").addEventListener("submit", submitChat);
  const mic = el("micBtn");
  if (mic) mic.addEventListener("click", startVoice);
  loadReminders();
  loadIntegrations();
  setInterval(loadReminders, 60000);
  el("chatPrompt").addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      el("chatCompose").requestSubmit();
    }
  });
  el("reader").addEventListener("submit", readPdf);
  const pf = el("providerForm");
  if (pf) pf.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const r = await postJSON("/settings/providers", {
        id: el("provId").value.trim(), base_url: el("provBase").value.trim(),
        model: el("provModel").value.trim(), api_key_env: el("provEnv").value.trim(),
        paid: false, daily_request_limit: 50});
      el("provResult").textContent = r.next + (r.has_key ? " Key found in environment." : " Key not set yet.");
      loadSettingsView();
    } catch (e) { el("provResult").textContent = e.message; }
  });
}

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------

function toggleTheme() {
  const root = document.documentElement;
  const next = root.dataset.theme === "light" ? "dark" : "light";
  root.dataset.theme = next;
  try {
    window.localStorage.setItem("aegis_theme", next);
  } catch (_err) {
    // Ignore storage unavailability.
  }
  setText("themeToggle", next === "light" ? "Dark theme" : "Light theme");
}

function initTheme() {
  let saved = "dark";
  try {
    saved = window.localStorage.getItem("aegis_theme") || "dark";
  } catch (_err) {
    saved = "dark";
  }
  document.documentElement.dataset.theme = saved === "light" ? "light" : "dark";
  setText("themeToggle", saved === "light" ? "Dark theme" : "Light theme");
}

function init() {
  initTheme();
  bindNavigation();
  bindForms();
  el("themeToggle").addEventListener("click", toggleTheme);
  el("advancedToggle").addEventListener("click", () => {
    const nav = el("advancedNav");
    setAdvancedExpanded(nav.hidden);
  });
  el("workspaceSelect").addEventListener("change", event => {
    setSelectedWorkspace(event.target.value);
  });

  // Phase 12A Home & Skills
  el("refreshHomeBtn").addEventListener("click", loadHomeView);
  el("reviewPendingBtn").addEventListener("click", () => {
    const first = state.pendingApprovals.find(item => item.proposal && item.proposal.status === "pending");
    if (!first) return;
    openApprovalModal({
      taskId: first.task.id,
      proposalId: first.proposal.id,
      summary: first.proposal.summary || "",
      toolName: first.proposal.tool_name || "",
      workspaceId: first.task.workspace_id || state.selectedWorkspace,
      alreadyApproved: false,
    });
  });
  el("skillCardHealth").addEventListener("click", () => showView("skill-health"));
  el("skillCardExplain").addEventListener("click", () => {
    showView("coding");
    switchCodingTab("analysis");
  });
  el("skillCardPatch").addEventListener("click", () => {
    showView("coding");
    switchCodingTab("patch");
  });
  el("skillHealthForm").addEventListener("submit", submitSkillHealthForm);
  el("skillHealthBackBtn").addEventListener("click", () => showView("home"));
  el("healthBackHomeBtn").addEventListener("click", () => showView("home"));
  el("healthCheckAgainBtn").addEventListener("click", () => {
    showView("skill-health");
    openSkillHealthView(state.selectedWorkspace);
  });
  el("genericResultHomeBtn").addEventListener("click", () => showView("home"));
  el("refreshSettingsBtn").addEventListener("click", loadSettingsView);

  // Approval Modal
  el("approvalCancelBtn").addEventListener("click", handleApprovalCancel);
  el("approvalContinueBtn").addEventListener("click", handleApprovalContinue);

  // Add Project Modal
  el("openAddProjectBtn").addEventListener("click", openAddProjectModal);
  el("addProjectCloseBtn").addEventListener("click", closeAddProjectModal);
  el("addProjectCancelBtn").addEventListener("click", closeAddProjectModal);
  el("pickFolderBtn").addEventListener("click", pickFolderForAddProject);
  el("addProjectId").addEventListener("input", () => {
    const val = el("addProjectId").value.trim();
    const ok = !val || /^[A-Za-z0-9_.-]{1,64}$/.test(val);
    setText("addProjectIdHint", ok ? "letters, numbers, . _ -" : "Invalid: use 1–64 letters, numbers, . _ -");
  });
  el("addProjectForm").addEventListener("submit", submitAddProject);

  // Advanced Phase 11B controls
  el("refreshTasks").addEventListener("click", () => {
    state.taskFilterWorkspace = null;
    loadTasks();
  });
  el("refreshProjects").addEventListener("click", loadProjectsView);
  el("runProjectHealth").addEventListener("click", startProjectHealthScan);
  el("openCodingFromProjects").addEventListener("click", () => showView("coding"));
  el("openProjectsFromCoding").addEventListener("click", () => showView("projects"));
  el("openTasksFromCoding").addEventListener("click", () => showView("tasks"));
  el("refreshCoding").addEventListener("click", loadCodingView);
  el("explorerUpBtn").addEventListener("click", () => {
    if (state.explorerParent !== null && state.explorerParent !== undefined) {
      loadWorkspaceDir(state.explorerParent);
    }
  });
  el("viewerAskBtn").addEventListener("click", () => {
    if (!state.activeFile) return;
    el("assistFilePath").value = state.activeFile.path;
    switchCodingTab("assistant");
  });
  el("viewerAnalyzeBtn").addEventListener("click", () => {
    if (!state.activeFile) return;
    el("analysisPath").value = state.activeFile.path;
    switchCodingTab("analysis");
  });
  el("viewerPlanBtn").addEventListener("click", () => {
    if (!state.activeFile) return;
    el("planPath").value = state.activeFile.path;
    switchCodingTab("plan");
  });
  el("viewerPatchBtn").addEventListener("click", () => {
    if (!state.activeFile) return;
    switchCodingTab("patch");
    if (typeof loadFileIntoPatchEditor === "function") loadFileIntoPatchEditor(state.activeFile.path);
  });
  document.querySelectorAll("[data-coding-tab]").forEach(btn => {
    btn.addEventListener("click", () => switchCodingTab(btn.dataset.codingTab));
  });
  document.querySelectorAll("[data-assist-preset]").forEach(btn => {
    btn.addEventListener("click", () => {
      el("assistPrompt").value = btn.dataset.assistPreset;
      el("assistPrompt").focus();
    });
  });
  el("assistForm").addEventListener("submit", submitCodingAssist);
  el("analysisForm").addEventListener("submit", submitCodeAnalysis);
  el("planForm").addEventListener("submit", submitCodingPlan);
  el("patchLoadBtn").addEventListener("click", () => loadFileIntoPatchEditor());
  el("patchPreviewBtn").addEventListener("click", previewCodingPatch);
  el("patchProposeBtn").addEventListener("click", createPatchProposal);
  el("patchRefreshListBtn").addEventListener("click", refreshPatchTaskList);
  el("patchRefreshLifecycleBtn").addEventListener("click", () => {
    if (state.activePatchTaskId) loadPatchLifecycleTask(state.activePatchTaskId);
  });
  el("viewLatestReportBtn").addEventListener("click", () => {
    const ov = state.workspaceOverviews[state.selectedWorkspace];
    if (ov && ov.latest_project_health && ov.latest_project_health.has_report) {
      loadProjectReport(ov.latest_project_health.task_id);
    }
  });
  el("viewProjectTasksBtn").addEventListener("click", () => {
    state.taskFilterWorkspace = state.selectedWorkspace;
    showView("tasks");
  });
  el("openProjectApprovalsBtn").addEventListener("click", () => {
    const ov = state.workspaceOverviews[state.selectedWorkspace];
    state.taskFilterWorkspace = state.selectedWorkspace;
    showView("tasks");
    if (ov && ov.pending_approvals && ov.pending_approvals.length) {
      loadTaskDetails(ov.pending_approvals[0].task_id);
    }
  });
  clearChat();
  setText("greetingHeading", greetingText());
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      if (!el("addProjectModalBackdrop").hidden) closeAddProjectModal();
      else if (!el("approvalModalBackdrop").hidden && !state.approvalInFlight) closeApprovalModal();
    }
  });
  document.addEventListener("visibilitychange", syncPolling);
  refreshOverview();
  startPolling();
}

init();
