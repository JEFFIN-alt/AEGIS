/* AEGIS Phase 11A: unified shell, dashboard, task approvals, and chat. */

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
    throw new ApiError(response.status, API_MESSAGES[response.status] || detail || "Request failed.");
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
  el(id).textContent = value == null ? "" : String(value);
}

function statusTone(value) {
  const status = String(value || "").toLowerCase();
  if (["ok", "completed", "verified", "approved", "connected", "running", "executed"].includes(status)) return "ok";
  if (["warning", "awaiting_approval", "pending", "paused", "unknown"].includes(status)) return "warn";
  if (["failed", "cancelled", "unavailable", "error", "rejected"].includes(status)) return "bad";
  return "";
}

function pill(value) {
  return create("span", value || "unknown", `pill ${statusTone(value)}`.trim());
}

function appendDetail(parent, label, value) {
  const line = create("span", "", "detail-line");
  const strong = create("strong", `${label}:`);
  line.append(strong, document.createTextNode(` ${value == null ? "—" : value}`));
  parent.append(line);
}

function showError(id, message) {
  const node = el(id);
  clear(node);
  if (message) node.append(create("div", message, "error"));
}

// ---------------------------------------------------------------------------
// Application state and navigation
// ---------------------------------------------------------------------------

const state = {
  selectedWorkspace: null,
  activeView: "dashboard",
  tasks: [],
  selectedTask: null,
  selectedProposals: [],
  pendingApprovals: [],
  providers: [],
  agentStatus: null,
  health: null,
  chatHistory: [],
  refreshInFlight: false,
  pollTimer: null,
};

const REAL_VIEWS = new Set(["dashboard", "chat", "tasks", "studio"]);
const VIEW_LABELS = {
  projects: "Projects",
  coding: "Coding Assistant",
  research: "Research",
  documents: "Documents",
  settings: "Settings",
  github: "GitHub monitoring",
};

function showView(name) {
  state.activeView = name;
  for (const view of ["dashboard", "chat", "tasks", "studio"]) {
    el(`view-${view}`).hidden = view !== name;
  }
  el("view-placeholder").hidden = REAL_VIEWS.has(name);
  document.querySelectorAll("[data-view]").forEach(button => {
    const active = button.dataset.view === name;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  if (!REAL_VIEWS.has(name)) {
    setText("placeholderTitle", VIEW_LABELS[name] || "Coming soon");
    setText("placeholderText", "This capability is planned for a later Phase 11 batch. No backend action is available in this release.");
  }
  if (name === "dashboard") refreshOverview();
  if (name === "tasks") loadTasks();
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
  const select = el("workspaceSelect");
  clear(select);
  if (!Array.isArray(workspaces) || workspaces.length === 0) {
    select.append(create("option", "No configured workspace"));
    state.selectedWorkspace = null;
    return;
  }
  workspaces.forEach(item => {
    const option = create("option", item.description ? `${item.id} · ${item.description}` : item.id);
    option.value = item.id;
    select.append(option);
  });
  state.selectedWorkspace = workspaces[0].id;
  select.value = state.selectedWorkspace;
}

function renderStatusCards() {
  const health = state.health;
  setText("systemMetric", health ? (health.status || "unknown") : "Unavailable");
  setText("systemMeta", health ? (health.mode || "local development") : "/health unavailable");

  const agent = state.agentStatus;
  setText("modelMetric", agent && agent.connected ? "Ready" : "Unavailable");
  setText("modelMeta", agent && agent.connected ? `${agent.model || "local model"} · ${agent.mode || "local"}` : "Local model is not connected");

  const providers = state.providers;
  const available = providers.filter(provider => provider.available).length;
  setText("providerMetric", providers.length ? `${available}/${providers.length}` : "0 configured");
  setText("providerMeta", providers.length ? "available providers" : "No provider configuration found");
  setText("approvalMetric", state.pendingApprovals.length);

  const chip = el("modelChip");
  const chatChip = el("chatModelStatus");
  const chipText = agent && agent.connected ? `${agent.model || "Local model"} · local` : "Local model unavailable";
  [chip, chatChip].forEach(node => {
    clear(node);
    const dot = create("span", "", `status-dot ${agent && agent.connected ? "ok" : "warn"}`.trim());
    node.append(dot, document.createTextNode(chipText));
  });
}

function renderRecentTasks() {
  const target = el("recentTasks");
  clear(target);
  state.tasks.slice(0, 10).forEach(task => {
    const row = create("div", "", "list-row");
    const button = create("button", `${task.kind} · ${task.status}`, "ghost");
    button.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(task.id);
    });
    const meta = create("span", task.workspace_id || "default", "meta");
    row.append(button, meta);
    target.append(row);
  });
}

function renderPendingApprovals() {
  const target = el("pendingApprovals");
  clear(target);
  state.pendingApprovals.forEach(item => {
    const row = create("div", "", "list-row");
    const button = create("button", item.proposal.summary || item.proposal.id, "ghost");
    button.addEventListener("click", () => {
      showView("tasks");
      loadTaskDetails(item.task.id);
    });
    row.append(button, pill(item.proposal.status));
    target.append(row);
  });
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
  state.tasks.forEach(task => {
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
    showError("dashboardError", errors.length ? errors[0] : "");
  } finally {
    state.refreshInFlight = false;
  }
}

function startPolling() {
  if (state.pollTimer || document.hidden) return;
  state.pollTimer = window.setInterval(() => {
    if (state.activeView === "dashboard" && !document.hidden) refreshOverview();
  }, 7000);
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
  heading.append(create("h2", task.kind || "Task"), pill(task.status));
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
  const result = task.result || state.selectedTask.run_receipt;
  if (result && Object.keys(result).length) {
    receiptPanel.append(create("div", JSON.stringify(result, null, 2), "output"));
  } else {
    receiptPanel.append(create("p", "No execution result recorded yet.", "muted"));
  }
  wrapper.append(receiptPanel);

  const proposalsPanel = create("section", "", "panel");
  proposalsPanel.append(create("h3", "Proposals"));
  if (!state.selectedProposals.length) proposalsPanel.append(create("p", "No proposals recorded.", "muted"));
  state.selectedProposals.forEach(proposal => {
    const row = create("div", "", "proposal-row");
    const info = create("div", "", "proposal-summary");
    info.append(create("strong", proposal.summary || proposal.id), create("div", `Expires ${proposal.expires_at || "unknown"}`, "meta"));
    info.append(create("div", `${proposal.id} · ${proposal.risk || "unknown"} risk · ${proposal.data_class || "unknown"} data`, "meta"));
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
  const pending = displayChat("AEGIS", "Waiting for a local reply…");
  try {
    const result = await postJSON("/chat", {prompt, history: state.chatHistory});
    displayChat(result.kind === "model" ? "Local model · unverified text" : "Capabilities", result.message);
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

function bindForms() {
  el("chatCompose").addEventListener("submit", submitChat);
  el("chatPrompt").addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      el("chatCompose").requestSubmit();
    }
  });
  el("reader").addEventListener("submit", readPdf);
}

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------

function init() {
  bindNavigation();
  bindForms();
  el("refreshDashboard").addEventListener("click", refreshOverview);
  el("refreshTasks").addEventListener("click", loadTasks);
  clearChat();
  document.addEventListener("visibilitychange", syncPolling);
  refreshOverview();
  startPolling();
}

init();
