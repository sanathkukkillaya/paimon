"use strict";

const $ = (id) => document.getElementById(id);
const rememberKey = "paimon-token-v2";
const rememberDays = 14;
function readRememberedToken() {
  try {
    const record = JSON.parse(localStorage.getItem(rememberKey) || "null");
    if (record && typeof record.token === "string" && Number.isFinite(record.expires_at) && record.expires_at > Date.now()) return record;
    if (record !== null) localStorage.removeItem(rememberKey);
  } catch (_) { try { localStorage.removeItem(rememberKey); } catch (_) {} }
  return null;
}
const rememberedAtBoot = readRememberedToken();
const sessionTokenAtBoot = sessionStorage.getItem("paimon-token") || "";
const session = { token: sessionTokenAtBoot || rememberedAtBoot?.token || "", remembered: Boolean(rememberedAtBoot && (!sessionTokenAtBoot || rememberedAtBoot.token === sessionTokenAtBoot)), realm: "", activeTask: "", busy: false, taskStates: new Map(), taskProgress: new Map() };
const terminal = new Set(["complete", "failed", "canceled", "needs_attention"]);

function api(path, options = {}) {
  return fetch(`/api${path}`, {
    ...options,
    headers: { "Authorization": `Bearer ${session.token}`, ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) },
    cache: "no-store",
  }).then(async (response) => {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) lock("Access token expired or invalid. Enter it again.");
      throw new Error(data.error || `Request failed (${response.status})`);
    }
    return data;
  });
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function newTaskId() {
  // `crypto.randomUUID()` requires a secure browser context. Keep an
  // explicitly insecure LAN test mode working without weakening production TLS.
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((value) => value.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function lock(message = "") {
  session.token = "";
  session.remembered = false;
  sessionStorage.removeItem("paimon-token");
  try { localStorage.removeItem(rememberKey); } catch (_) {}
  $("app").hidden = true;
  $("login").hidden = false;
  $("logout").hidden = true;
  $("login-error").textContent = message;
}

function contrastColor(hex) {
  const rgb = hex.slice(1).match(/../g).map((part) => parseInt(part, 16) / 255).map((value) => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
  const luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
  return luminance > 0.179 ? "#101820" : "#ffffff";
}

function renderRealm(info) {
  const label = info.label || info.realm;
  const color = info.color || "#5b5f66";
  session.realm = info.realm;
  document.title = `Paimon · ${label}`;
  $("realm-label").textContent = `Paimon · ${label}`;
  $("realm-banner").textContent = `${label} REALM`;
  $("realm-banner").style.setProperty("--realm-color", color);
  $("realm-banner").style.setProperty("--realm-ink", contrastColor(color));
  document.querySelector('meta[name="theme-color"]').content = color;
  $("send-label").textContent = `Send to ${label}`;
  const notice = $("realm-notice");
  notice.textContent = info.notice || "";
  notice.hidden = !info.notice;
  const links = $("realm-links");
  links.replaceChildren();
  for (const item of info.links || []) {
    const link = document.createElement("a");
    link.href = item.url;
    link.textContent = item.name;
    links.append(link);
  }
  $("realm-switcher").hidden = !links.childElementCount;
}

async function connect(token, remember = false, preserveRememberedExpiry = false) {
  session.token = token.trim();
  const result = await api("/realm");
  sessionStorage.setItem("paimon-token", session.token);
  session.remembered = Boolean(remember);
  if (session.remembered) {
    if (!preserveRememberedExpiry) {
      try { localStorage.setItem(rememberKey, JSON.stringify({ token: session.token, expires_at: Date.now() + rememberDays * 86400000 })); } catch (_) {}
    }
  } else {
    try { localStorage.removeItem(rememberKey); } catch (_) {}
  }
  renderRealm(result);
  $("login").hidden = true;
  $("app").hidden = false;
  $("logout").hidden = false;
  await refreshAll();
}

function renderConversation(messages) {
  const root = $("conversation");
  if (!root) return;
  const nearBottom = root.scrollHeight - root.scrollTop - root.clientHeight < 40;
  root.replaceChildren();
  const clearBtn = $("clear-chat");
  if (clearBtn) clearBtn.disabled = !messages.length;
  if (!messages.length) {
    root.append(element("p", "empty", "No messages yet."));
    return;
  }
  for (const item of messages) {
    const role = item.role === "user" ? "user" : "assistant";
    const bubble = element("article", `message ${role}`);
    bubble.append(
      element("p", "message-role", role === "user" ? "You" : "Paimon"),
      element("p", "message-body", String(item.content || "")),
    );
    root.append(bubble);
  }
  if (nearBottom) root.scrollTop = root.scrollHeight;
}

function renderTasks(tasks) {
  const root = $("tasks");
  root.replaceChildren();
  if (!tasks.length) root.append(element("p", "empty", "No tasks yet."));
  for (const task of [...tasks].sort((a, b) => b.updated_at.localeCompare(a.updated_at)).slice(0, 30)) {
    const card = element("article", "task");
    card.dataset.taskId = task.task_id;
    const top = element("div", "task-top");
    top.append(element("h3", "", task.title || task.task_id), element("span", `state ${task.state}`, task.state.replaceAll("_", " ")));
    card.append(top, element("p", "", `${task.realm} · ${new Date(task.updated_at).toLocaleString()}`));
    if (task.state === "running") {
      const progress = session.taskProgress.get(task.task_id);
      if (progress) card.append(element("p", "task-progress", progress.message));
      const cancel = element("button", "danger", "Cancel task");
      cancel.type = "button";
      cancel.addEventListener("click", () => cancelTask(task.task_id));
      card.append(cancel);
    }
    card.addEventListener("click", (event) => {
      if (event.target.closest("button")) return;
      showTaskResult(task.task_id, card, true);
    });
    root.append(card);
  }
}

async function showTaskResult(taskId, card, toggle = false) {
  const existing = card.querySelector(".result");
  if (existing) { if (toggle) existing.remove(); return; }
  try {
    const data = await api(`/tasks/${encodeURIComponent(taskId)}/events`);
    const completed = data.events.filter((event) => event.type === "worker.completed" && event.payload && event.payload.message).at(-1);
    const failed = data.events.filter((event) => ["worker.failed", "worker.needs_attention", "worker.approval_failed"].includes(event.type)).at(-1);
    const canceled = data.events.filter((event) => event.type === "worker.canceled").at(-1);
    let output = "No completed response yet.";
    if (completed) output = completed.payload.message;
    else if (failed) output = `Error: ${failed.payload?.error || failed.payload?.message || "Paimon could not complete this task."}`;
    else if (canceled) output = "Task canceled.";
    card.append(element("p", "result", output));
  } catch (error) { if (error.message === "unauthorized") lock(error.message); }
}

function renderApprovals(items) {
  const root = $("approvals");
  root.replaceChildren();
  $("approval-count").textContent = String(items.length);
  if (!items.length) root.append(element("p", "empty", "No pending approvals."));
  for (const item of items) {
    const card = element("article", "approval");
    card.append(element("h3", "", item.summary || `${item.tool} needs approval`));
    const detail = element("p", "", `${item.risk} · ${item.tool} · task ${item.task_id || "unknown"}`);
    card.append(detail);
    if (item.expires_at) {
      const expiry = new Date(item.expires_at);
      const expiryText = Number.isNaN(expiry.getTime()) ? item.expires_at : expiry.toLocaleString();
      card.append(element("p", "muted", `Expires ${expiryText}`));
    }
    const actions = element("div", "approval-actions");
    for (const [label, approved, style] of [["Approve", true, "primary"], ["Reject", false, "danger"]]) {
      const button = element("button", style, label);
      button.type = "button";
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const result = await api(`/approvals/${encodeURIComponent(item.approval_id)}`, { method: "POST", body: JSON.stringify({ task_id: item.task_id, approved }) });
          await refreshAll();
          if (result.task && ["complete", "failed", "needs_attention"].includes(result.task.state)) {
            const taskCard = [...$("tasks").children].find((node) => node.dataset.taskId === item.task_id);
            if (taskCard) await showTaskResult(item.task_id, taskCard);
          }
        } catch (error) {
          if (error.message === "unauthorized") lock(error.message);
          else { $("task-error").textContent = error.message; button.disabled = false; }
        }
      });
      actions.append(button);
    }
    card.append(actions);
    root.append(card);
  }
}

function renderFactProposals(items) {
  const root = $("fact-proposals");
  if (!root) return;
  root.replaceChildren();
  const count = $("proposal-count");
  if (count) count.textContent = String(items.length);
  if (!items.length) {
    root.append(element("p", "empty", "No pending fact proposals."));
    return;
  }
  for (const item of items) {
    const action = item.action === "forget" ? "forget" : "remember";
    const card = element("article", "approval proposal");
    card.append(
      element("span", `proposal-badge ${action}`, action === "forget" ? "Forget fact" : "Remember fact"),
      element("h3", "proposal-text", String(item.text || "")),
    );
    const metaParts = [];
    if (item.source) metaParts.push(`source: ${item.source}`);
    if (item.proposed_at) {
      const proposed = new Date(item.proposed_at);
      metaParts.push(Number.isNaN(proposed.getTime()) ? String(item.proposed_at) : proposed.toLocaleString());
    }
    if (metaParts.length) card.append(element("p", "", metaParts.join(" · ")));
    const actions = element("div", "approval-actions");
    const buttons = [];
    for (const [label, approved, style] of [["Approve", true, "primary"], ["Reject", false, "danger"]]) {
      const button = element("button", style, label);
      button.type = "button";
      button.addEventListener("click", async () => {
        for (const btn of buttons) btn.disabled = true;
        $("task-error").textContent = "";
        try {
          await api(`/facts/proposals/${encodeURIComponent(item.id)}`, {
            method: "POST",
            body: JSON.stringify({ approved }),
          });
          await refreshAll();
        } catch (error) {
          if (error.message === "unauthorized") lock("Access token expired or invalid. Enter it again.");
          else {
            $("task-error").textContent = error.message;
            for (const btn of buttons) btn.disabled = false;
          }
        }
      });
      buttons.push(button);
      actions.append(button);
    }
    card.append(actions);
    root.append(card);
  }
}

async function refreshAll() {
  try {
    const [tasks, approvals, proposals, conversation] = await Promise.all([
      api("/tasks"),
      api("/approvals"),
      api("/facts/proposals"),
      api("/conversation"),
    ]);
    const taskItems = tasks.tasks || [];
    const running = taskItems.filter((task) => task.state === "running");
    const progress = await Promise.all(running.map(async (task) => {
      try {
        const data = await api(`/tasks/${encodeURIComponent(task.task_id)}/events`);
        return [task.task_id, PaimonProgress.formatProgress(data.events, task.created_at)];
      } catch (_) { return [task.task_id, null]; }
    }));
    session.taskProgress = new Map(progress.filter(([, value]) => value));
    const completedNow = taskItems.filter((task) =>
      task.state === "complete" && session.taskStates.get(task.task_id) !== "complete");
    for (const task of taskItems) session.taskStates.set(task.task_id, task.state);
    renderConversation(conversation.messages || []);
    renderTasks(taskItems);
    renderApprovals(approvals.approvals || []);
    renderFactProposals(proposals.proposals || []);
    if (completedNow.length) {
      const latest = completedNow.sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
      const card = [...$("tasks").children].find((node) => node.dataset.taskId === latest.task_id);
      if (card) await showTaskResult(latest.task_id, card);
    }
    $("connection").textContent = "Connected";
    $("connection").className = "status-pill online";
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString()}`;
    if (session.activeTask) await refreshActive();
  } catch (error) {
    $("connection").textContent = "Offline";
    $("connection").className = "status-pill offline";
    if (error.message === "unauthorized") lock("Access token expired or invalid. Enter it again.");
  }
}

async function refreshActive() {
  if (!session.activeTask) return;
  try {
    const data = await api(`/tasks/${encodeURIComponent(session.activeTask)}`);
    const task = data.task;
    const progress = session.taskProgress.get(task.task_id);
    $("active-state").textContent = task.state === "running" && progress
      ? progress.message
      : `Task state: ${task.state}${task.message ? ` · ${task.message}` : ""}`;
    if (terminal.has(task.state) || task.state === "waiting_approval") {
      session.activeTask = "";
      $("active-card").hidden = true;
      await refreshAll();
    }
  } catch (_) { /* The next refresh will report connection state. */ }
}

async function clearConversation() {
  const button = $("clear-chat");
  if (button) button.disabled = true;
  $("task-error").textContent = "";
  try {
    const data = await api("/conversation/reset", { method: "POST" });
    renderConversation(data.messages || []);
  } catch (error) {
    if (error.message === "unauthorized") lock("Access token expired or invalid. Enter it again.");
    else $("task-error").textContent = error.message;
  } finally {
    if (button) button.disabled = !$("conversation")?.querySelector(".message");
  }
}

async function cancelTask(taskId) {
  try {
    await api(`/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
    if (session.activeTask === taskId) session.activeTask = "";
    $("active-card").hidden = true;
    await refreshAll();
  } catch (error) { $("task-error").textContent = error.message; }
}

if (location.protocol === "file:") {
  $("login-error").textContent = "Open Paimon through its local server, not this file. Start it with: .\\venv\\Scripts\\python.exe .\\pwa_server.py --realm personal";
} else {
$("file-instructions").hidden = true;
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("login-error").textContent = "";
  try { await connect($("token").value, $("remember-token").checked); $("token").value = ""; }
  catch (error) { lock(error.message); }
});

$("logout").addEventListener("click", () => lock());
$("refresh").addEventListener("click", refreshAll);
$("clear-chat").addEventListener("click", clearConversation);
$("cancel-task").addEventListener("click", () => cancelTask(session.activeTask));
$("task-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (session.busy) return;
  const prompt = $("prompt").value.trim();
  if (!prompt) return;
  const taskId = newTaskId();
  session.activeTask = taskId;
  session.busy = true;
  $("task-error").textContent = "";
  $("active-title").textContent = prompt.slice(0, 100);
  $("active-state").textContent = "Starting task…";
  $("active-card").hidden = false;
  $("task-form").querySelector("button").disabled = true;
  try {
    const result = await api("/tasks", { method: "POST", body: JSON.stringify({ task_id: taskId, prompt, realm: session.realm }) });
    $("active-state").textContent = `Task state: ${result.task.state}${result.task.message ? ` · ${result.task.message}` : ""}`;
    $("prompt").value = "";
    await refreshAll();
    if (["complete", "failed", "needs_attention"].includes(result.task.state)) {
      const taskCard = [...$("tasks").children].find((node) => node.dataset.taskId === taskId);
      if (taskCard) await showTaskResult(taskId, taskCard);
    }
  } catch (error) {
    $("task-error").textContent = error.message;
    session.activeTask = "";
    $("active-card").hidden = true;
    if (error.message === "unauthorized") lock("Access token expired or invalid. Enter it again.");
  } finally {
    session.busy = false;
    $("task-form").querySelector("button").disabled = false;
  }
});

if (window.isSecureContext && "serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
if (session.remembered) $("remember-token").checked = true;
if (session.token) connect(session.token, session.remembered, Boolean(rememberedAtBoot && session.remembered)).catch((error) => lock(error.message));
setInterval(() => { if (session.token) refreshAll(); }, 5000);
}
