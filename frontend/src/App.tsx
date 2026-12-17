import * as React from "react";
import { Menu, PanelRightClose, PanelRightOpen } from "lucide-react";
import type { A2uiAction } from "@/a2ui/types";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { approvalToA2uiSurface, factProposalToA2uiSurface } from "@/a2ui/adapters";
import { ActivityView } from "@/components/ActivityView";
import { ChatView, PendingStatusPill } from "@/components/ChatView";
import { LoginScreen } from "@/components/LoginScreen";
import { MemoryView } from "@/components/MemoryView";
import { Sidebar, type NavTab } from "@/components/Sidebar";
import { Badge } from "@/components/ui/badge";
import {
  ApiError,
  apiRequest,
  clearStoredTokens,
  contrastColor,
  formatProgress,
  newId,
  persistToken,
  readStoredToken,
} from "@/lib/api";
import type { PaimonState, RealmInfo, TaskEvent } from "@/lib/types";

const ACTIVE_SESSION_STORAGE_KEY = "paimon-active-session";

export function App() {
  const initialStored = React.useMemo(() => readStoredToken(), []);
  const [token, setToken] = React.useState(initialStored.token);
  const [authenticated, setAuthenticated] = React.useState(false);
  const [connecting, setConnecting] = React.useState(Boolean(initialStored.token));
  const [loginError, setLoginError] = React.useState("");

  const [realm, setRealm] = React.useState<RealmInfo | null>(null);
  const [state, setState] = React.useState<PaimonState>({
    active_session: null,
    sessions: [],
    tasks: [],
    approvals: [],
    proposals: [],
    facts: [],
    messages: [],
  });
  const [activeSessionId, setActiveSessionId] = React.useState<string | null>(() => {
    try {
      return sessionStorage.getItem(ACTIVE_SESSION_STORAGE_KEY) || null;
    } catch {
      return null;
    }
  });
  const [activeTab, setActiveTab] = React.useState<NavTab>("chat");
  const [sidebarOpen, setSidebarOpen] = React.useState(false);
  const [inspectorOpen, setInspectorOpen] = React.useState(true);
  const [connected, setConnected] = React.useState(false);

  const [busy, setBusy] = React.useState(false);
  const [actionBusy, setActionBusy] = React.useState(false);
  const [taskError, setTaskError] = React.useState("");
  const [pendingPrompt, setPendingPrompt] = React.useState<string | null>(null);
  const [activeTaskId, setActiveTaskId] = React.useState<string | null>(null);
  const [taskProgress, setTaskProgress] = React.useState<Map<string, string>>(new Map());

  const activeSessionRef = React.useRef<string | null>(activeSessionId);
  activeSessionRef.current = activeSessionId;

  const lock = React.useCallback((message = "") => {
    clearStoredTokens();
    setToken("");
    setAuthenticated(false);
    setConnected(false);
    setConnecting(false);
    setActiveTaskId(null);
    setPendingPrompt(null);
    setLoginError(message);
  }, []);

  const handleUnauthorized = React.useCallback(() => {
    lock("Access token expired or invalid. Enter it again.");
  }, [lock]);

  const selectSession = React.useCallback((sid: string | null) => {
    setActiveSessionId(sid);
    activeSessionRef.current = sid;
    try {
      if (sid) sessionStorage.setItem(ACTIVE_SESSION_STORAGE_KEY, sid);
      else sessionStorage.removeItem(ACTIVE_SESSION_STORAGE_KEY);
    } catch {
      // ignore
    }
  }, []);

  const refreshState = React.useCallback(
    async (explicitSessionId?: string | null, authToken?: string) => {
      const tok = authToken ?? token;
      if (!tok) return;
      const sid = explicitSessionId !== undefined ? explicitSessionId : activeSessionRef.current;
      const query = sid ? `?session_id=${encodeURIComponent(sid)}` : "";
      try {
        const next = await apiRequest<PaimonState>(`/state${query}`, tok, {}, handleUnauthorized);
        setState(next);
        if (!sid && next.active_session) {
          selectSession(next.active_session);
        } else if (sid && !next.sessions.some((s) => s.id === sid) && next.sessions.length > 0 && !pendingPrompt) {
          // If the currently viewed session was deleted elsewhere, jump to latest.
          selectSession(next.sessions[0].id);
        }
        const running = (next.tasks || []).filter((t) => t.state === "running");
        if (running.length > 0) {
          const entries = await Promise.all(
            running.map(async (task) => {
              try {
                const ev = await apiRequest<{ events: TaskEvent[] }>(
                  `/tasks/${encodeURIComponent(task.task_id)}/events`,
                  tok,
                  {},
                  handleUnauthorized,
                );
                return [task.task_id, formatProgress(ev.events, task.created_at).message] as const;
              } catch {
                return [task.task_id, "Running…"] as const;
              }
            }),
          );
          setTaskProgress(new Map(entries));
        } else {
          setTaskProgress(new Map());
        }
        setConnected(true);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) return;
        setConnected(false);
      }
    },
    [token, handleUnauthorized, selectSession, pendingPrompt],
  );

  const connect = React.useCallback(
    async (candidateToken: string, remember: boolean, preserveExpiry = false) => {
      setConnecting(true);
      setLoginError("");
      try {
        const info = await apiRequest<RealmInfo>("/realm", candidateToken);
        persistToken(candidateToken, remember, preserveExpiry);
        setToken(candidateToken);
        setRealm(info);
        setAuthenticated(true);
        const label = info.label || info.realm;
        document.title = `Paimon · ${label}`;
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta && info.color) meta.setAttribute("content", info.color);
        await refreshState(activeSessionRef.current, candidateToken);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Could not connect";
        lock(msg);
      } finally {
        setConnecting(false);
      }
    },
    [lock, refreshState],
  );

  React.useEffect(() => {
    if (initialStored.token) {
      connect(initialStored.token, initialStored.remembered, initialStored.preserveExpiry);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  React.useEffect(() => {
    if (!authenticated || !token) return;
    const timer = window.setInterval(() => {
      refreshState();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [authenticated, token, refreshState]);

  React.useEffect(() => {
    if (typeof window !== "undefined" && window.isSecureContext && "serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }, []);

  const handleNewChat = async () => {
    if (!token) return;
    setTaskError("");
    const sid = newId().replaceAll("-", "").slice(0, 12);
    try {
      await apiRequest<{ session: { id: string } }>(
        "/sessions",
        token,
        { method: "POST", body: JSON.stringify({ session_id: sid, title: "New chat" }) },
        handleUnauthorized,
      );
      selectSession(sid);
      await refreshState(sid);
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Could not create chat");
    }
  };

  const handleSelectSession = async (sid: string) => {
    selectSession(sid);
    await refreshState(sid);
  };

  const handleRenameSession = async (sid: string, title: string) => {
    if (!token) return;
    try {
      await apiRequest(
        `/sessions/${encodeURIComponent(sid)}/rename`,
        token,
        { method: "POST", body: JSON.stringify({ title }) },
        handleUnauthorized,
      );
      await refreshState();
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Could not rename chat");
    }
  };

  const handleDeleteSession = async (sid: string) => {
    if (!token) return;
    try {
      await apiRequest(
        `/sessions/${encodeURIComponent(sid)}/delete`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        handleUnauthorized,
      );
      const remaining = state.sessions.filter((s) => s.id !== sid);
      const nextSid = sid === activeSessionId ? (remaining[0]?.id ?? null) : activeSessionId;
      selectSession(nextSid);
      await refreshState(nextSid);
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Could not delete chat");
    }
  };

  const handleClearSession = async () => {
    if (!token) return;
    try {
      await apiRequest(
        "/conversation/reset",
        token,
        { method: "POST", body: JSON.stringify({ session_id: activeSessionId }) },
        handleUnauthorized,
      );
      await refreshState();
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Could not clear chat");
    }
  };

  const handleSend = async (prompt: string) => {
    if (!token || busy) return;
    setTaskError("");
    let sid = activeSessionId;
    if (!sid) {
      sid = newId().replaceAll("-", "").slice(0, 12);
      try {
        await apiRequest(
          "/sessions",
          token,
          { method: "POST", body: JSON.stringify({ session_id: sid, title: "New chat" }) },
          handleUnauthorized,
        );
        selectSession(sid);
      } catch (err) {
        setTaskError(err instanceof Error ? err.message : "Could not start chat session");
        return;
      }
    }

    const taskId = newId();
    setActiveTaskId(taskId);
    setPendingPrompt(prompt);
    setBusy(true);
    try {
      const result = await apiRequest<{ task: { state: string; message?: string } }>(
        "/tasks",
        token,
        {
          method: "POST",
          body: JSON.stringify({
            task_id: taskId,
            prompt,
            realm: realm?.realm || "personal",
            session_id: sid,
          }),
        },
        handleUnauthorized,
      );
      if (result.task.state === "failed" && result.task.message) {
        setTaskError(result.task.message);
      }
      await refreshState(sid);
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setPendingPrompt(null);
      setActiveTaskId(null);
      setBusy(false);
    }
  };

  const handleCancelTask = async (taskId: string) => {
    if (!token) return;
    try {
      await apiRequest(`/tasks/${encodeURIComponent(taskId)}/cancel`, token, { method: "POST" }, handleUnauthorized);
      if (activeTaskId === taskId) {
        setActiveTaskId(null);
        setPendingPrompt(null);
      }
      await refreshState();
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Cancel failed");
    }
  };

  const handleA2uiAction = async (action: A2uiAction) => {
    if (!token || actionBusy) return;
    setTaskError("");
    setActionBusy(true);
    try {
      const ctx = action.context || {};
      if (action.name === "approval.decide") {
        const approvalId = String(ctx.approval_id || "");
        const taskId = String(ctx.task_id || "");
        const approved = Boolean(ctx.approved);
        const res = await apiRequest<{ task: { state: string; message?: string } }>(
          `/approvals/${encodeURIComponent(approvalId)}`,
          token,
          { method: "POST", body: JSON.stringify({ task_id: taskId, approved }) },
          handleUnauthorized,
        );
        if (res.task?.state === "failed" && res.task?.message) {
          setTaskError(res.task.message);
        }
      } else if (action.name === "proposal.decide") {
        const id = String(ctx.id || "");
        const approved = Boolean(ctx.approved);
        await apiRequest(
          `/facts/proposals/${encodeURIComponent(id)}`,
          token,
          { method: "POST", body: JSON.stringify({ approved }) },
          handleUnauthorized,
        );
      }
      await refreshState();
    } catch (err) {
      setTaskError(err instanceof Error ? err.message : "Action failed");
    } finally {
      setActionBusy(false);
    }
  };

  const handleLoadTaskEvents = async (taskId: string) => {
    const res = await apiRequest<{ events: TaskEvent[] }>(
      `/tasks/${encodeURIComponent(taskId)}/events`,
      token,
      {},
      handleUnauthorized,
    );
    return res.events || [];
  };

  if (!authenticated) {
    return (
      <LoginScreen
        initialRemember={initialStored.remembered}
        error={loginError}
        connecting={connecting}
        onConnect={(tok, remember) => connect(tok, remember, false)}
      />
    );
  }

  const realmLabel = realm?.label || realm?.realm || "personal";
  const realmColor = realm?.color || "#1f5fbf";
  const realmInk = contrastColor(realmColor);
  const activeTask =
    (activeTaskId && state.tasks.find((t) => t.task_id === activeTaskId)) ||
    state.tasks.find((t) => t.state === "running") ||
    null;
  const activeProgressText = activeTask ? taskProgress.get(activeTask.task_id) || null : null;
  const pendingCount = state.approvals.length + state.proposals.length;

  return (
    <div className="flex h-full w-full overflow-hidden bg-[#131314] text-[#e3e5ea]">
      <Sidebar
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        realm={realm}
        connected={connected}
        sessions={state.sessions}
        activeSessionId={activeSessionId}
        activeTab={activeTab}
        pendingApprovalsCount={state.approvals.length}
        pendingProposalsCount={state.proposals.length}
        factsCount={state.facts.length}
        onSelectTab={setActiveTab}
        onNewChat={handleNewChat}
        onSelectSession={handleSelectSession}
        onRenameSession={handleRenameSession}
        onDeleteSession={handleDeleteSession}
        onLock={() => lock("")}
      />

      {/* Center Column */}
      <div className="flex flex-1 flex-col min-w-0 h-full">
        {/* Top Bar */}
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[#2b2d34] bg-[#131314] px-3 sm:px-5">
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={() => setSidebarOpen(true)}
              aria-label="Open menu"
              className="lg:hidden rounded-xl p-2 text-[#c4c7cf] hover:bg-[#24262b] cursor-pointer"
            >
              <Menu className="h-5 w-5" />
            </button>
            <span
              className="rounded-lg px-2.5 py-1 text-[11px] font-extrabold uppercase tracking-wider shrink-0"
              style={{ backgroundColor: realmColor, color: realmInk }}
            >
              {realmLabel}
            </span>
            <h1 className="text-sm font-medium text-[#e3e5ea] truncate">
              {activeTab === "chat"
                ? state.sessions.find((s) => s.id === activeSessionId)?.title || "New chat"
                : activeTab === "memory"
                  ? "Memory & Facts"
                  : "Approvals & Tasks"}
            </h1>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <PendingStatusPill
              approvalsCount={state.approvals.length}
              proposalsCount={state.proposals.length}
              onClick={() => setActiveTab(state.approvals.length > 0 ? "activity" : "memory")}
            />
            <button
              type="button"
              onClick={() => setInspectorOpen((v) => !v)}
              aria-label="Toggle right panel"
              className="hidden xl:inline-flex items-center gap-1.5 rounded-xl border border-[#353841] bg-[#1b1c1f] px-2.5 py-1.5 text-xs text-[#9aa0aa] hover:text-[#e3e5ea] cursor-pointer"
            >
              {inspectorOpen ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}
              <span>{pendingCount > 0 ? `Review (${pendingCount})` : "Memory"}</span>
            </button>
          </div>
        </header>

        {/* Active View */}
        {activeTab === "chat" && (
          <ChatView
            realmLabel={realmLabel}
            realmNotice={realm?.notice || ""}
            messages={state.messages}
            pendingOptimisticPrompt={pendingPrompt}
            activeTask={activeTask}
            activeProgressText={activeProgressText}
            approvals={state.approvals}
            proposals={state.proposals}
            busy={busy}
            error={taskError}
            actionBusy={actionBusy}
            onSend={handleSend}
            onCancelTask={handleCancelTask}
            onA2uiAction={handleA2uiAction}
            onClearSession={handleClearSession}
          />
        )}

        {activeTab === "memory" && (
          <MemoryView
            proposals={state.proposals}
            facts={state.facts}
            actionBusy={actionBusy}
            onA2uiAction={handleA2uiAction}
          />
        )}

        {activeTab === "activity" && (
          <ActivityView
            approvals={state.approvals}
            tasks={state.tasks}
            taskProgress={taskProgress}
            actionBusy={actionBusy}
            onA2uiAction={handleA2uiAction}
            onCancelTask={handleCancelTask}
            onRefresh={() => refreshState()}
            onLoadTaskEvents={handleLoadTaskEvents}
          />
        )}
      </div>

      {/* Wide-screen Inspector Panel */}
      {inspectorOpen && (
        <aside className="hidden xl:flex w-80 shrink-0 flex-col border-l border-[#2b2d34] bg-[#18191c] overflow-y-auto p-4 space-y-5">
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold uppercase tracking-wider text-[#9aa0aa]">
                Pending Approvals
              </h2>
              <Badge tone={state.approvals.length > 0 ? "warn" : "neutral"}>
                {state.approvals.length}
              </Badge>
            </div>
            {state.approvals.length === 0 ? (
              <p className="text-xs text-[#727782]">No actions waiting for approval.</p>
            ) : (
              state.approvals.map((item) => (
                <A2uiSurfaceRenderer
                  key={item.approval_id}
                  surface={approvalToA2uiSurface(item)}
                  busy={actionBusy}
                  onAction={handleA2uiAction}
                />
              ))
            )}
          </div>

          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold uppercase tracking-wider text-[#9aa0aa]">
                Fact Proposals
              </h2>
              <Badge tone={state.proposals.length > 0 ? "accent" : "neutral"}>
                {state.proposals.length}
              </Badge>
            </div>
            {state.proposals.length === 0 ? (
              <p className="text-xs text-[#727782]">No proposed memory updates.</p>
            ) : (
              state.proposals.map((item) => (
                <A2uiSurfaceRenderer
                  key={item.id}
                  surface={factProposalToA2uiSurface(item)}
                  busy={actionBusy}
                  onAction={handleA2uiAction}
                />
              ))
            )}
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold uppercase tracking-wider text-[#9aa0aa]">
                Known Facts
              </h2>
              <Badge>{state.facts.length}</Badge>
            </div>
            {state.facts.length === 0 ? (
              <p className="text-xs text-[#727782]">No saved facts yet.</p>
            ) : (
              <ul className="space-y-1.5 text-xs text-[#c4c7cf]">
                {state.facts.slice(0, 12).map((fact, i) => (
                  <li key={`${i}-${fact.slice(0, 12)}`} className="rounded-xl bg-[#1b1c1f] border border-[#2b2d34] px-3 py-2 break-words">
                    {fact}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </aside>
      )}
    </div>
  );
}
