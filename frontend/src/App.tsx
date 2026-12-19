import * as React from "react";
import { Menu, PanelRightClose, PanelRightOpen, X } from "lucide-react";
import type { A2uiAction } from "@/a2ui/types";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { approvalToA2uiSurface, factProposalToA2uiSurface, skillProposalToA2uiSurface } from "@/a2ui/adapters";
import { ActivityView } from "@/components/ActivityView";
import { ChatView, PendingStatusPill } from "@/components/ChatView";
import { DevicesView } from "@/components/DevicesView";
import { LoginScreen } from "@/components/LoginScreen";
import { MemoryView } from "@/components/MemoryView";
import { RemindersView } from "@/components/RemindersView";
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
import type {
  DeviceTokenInfo,
  DeviceTokensResponse,
  IssuedDeviceTokenResponse,
  PaimonState,
  RealmInfo,
  RevokedDeviceTokenResponse,
  TaskEvent,
} from "@/lib/types";

const ACTIVE_SESSION_STORAGE_KEY = "paimon-active-session";

interface PendingSubmission {
  sessionId: string;
  taskId: string;
  prompt: string;
}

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
    skill_proposals: [],
    skills: [],
    reminders: [],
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
  const [inspectorOpen, setInspectorOpen] = React.useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 1280 : true,
  );
  const [connected, setConnected] = React.useState(false);

  const [actionBusy, setActionBusy] = React.useState(false);
  const [globalError, setGlobalError] = React.useState("");
  const [sessionErrors, setSessionErrors] = React.useState<Record<string, string>>({});
  const [pendingSubmissions, setPendingSubmissions] = React.useState<Record<string, PendingSubmission>>({});
  const [taskProgress, setTaskProgress] = React.useState<Map<string, string>>(new Map());
  const [deviceTokens, setDeviceTokens] = React.useState<DeviceTokenInfo[]>([]);
  const [authKind, setAuthKind] = React.useState<string>("bootstrap");
  const [currentTokenId, setCurrentTokenId] = React.useState<string | null>(null);
  const [devicesLoading, setDevicesLoading] = React.useState(false);
  const [devicesBusy, setDevicesBusy] = React.useState(false);
  const [devicesError, setDevicesError] = React.useState("");
  const [issuedDeviceToken, setIssuedDeviceToken] = React.useState<IssuedDeviceTokenResponse | null>(null);

  const activeSessionRef = React.useRef<string | null>(activeSessionId);
  activeSessionRef.current = activeSessionId;
  const pendingRef = React.useRef(pendingSubmissions);
  pendingRef.current = pendingSubmissions;

  const setSessionError = React.useCallback((sid: string | null, message: string) => {
    if (!sid) {
      setGlobalError(message);
      return;
    }
    setSessionErrors((prev) => {
      if (!message) {
        if (!(sid in prev)) return prev;
        const copy = { ...prev };
        delete copy[sid];
        return copy;
      }
      return { ...prev, [sid]: message };
    });
  }, []);

  const lock = React.useCallback((message = "") => {
    clearStoredTokens();
    setToken("");
    setAuthenticated(false);
    setConnected(false);
    setConnecting(false);
    setPendingSubmissions({});
    setSessionErrors({});
    setGlobalError("");
    setDeviceTokens([]);
    setCurrentTokenId(null);
    setIssuedDeviceToken(null);
    setDevicesError("");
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
      const requestedSid = explicitSessionId !== undefined ? explicitSessionId : activeSessionRef.current;
      const query = requestedSid ? `?session_id=${encodeURIComponent(requestedSid)}` : "";
      try {
        const next = await apiRequest<PaimonState>(`/state${query}`, tok, {}, handleUnauthorized);
        const currentSid = activeSessionRef.current;
        const staleMessages = requestedSid !== null && currentSid !== null && requestedSid !== currentSid;

        setState((prev) => ({
          ...next,
          messages: staleMessages ? prev.messages : next.messages,
        }));

        if (!requestedSid && next.active_session && !currentSid) {
          selectSession(next.active_session);
        } else if (
          requestedSid &&
          requestedSid === currentSid &&
          !next.sessions.some((s) => s.id === requestedSid) &&
          next.sessions.length > 0 &&
          !pendingRef.current[requestedSid]
        ) {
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
    [token, handleUnauthorized, selectSession],
  );

  const refreshDevices = React.useCallback(
    async (authToken?: string) => {
      const tok = authToken ?? token;
      if (!tok) return;
      setDevicesLoading(true);
      try {
        const res = await apiRequest<DeviceTokensResponse>("/tokens", tok, {}, handleUnauthorized);
        setDeviceTokens(res.tokens || []);
        setAuthKind(res.auth_kind || "bootstrap");
        setCurrentTokenId(res.current_token_id ?? null);
        setDevicesError("");
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) return;
        setDevicesError(err instanceof Error ? err.message : "Could not load device tokens");
      } finally {
        setDevicesLoading(false);
      }
    },
    [token, handleUnauthorized],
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
        await refreshDevices(candidateToken);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Could not connect";
        lock(msg);
      } finally {
        setConnecting(false);
      }
    },
    [lock, refreshState, refreshDevices],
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
    setGlobalError("");
    const sid = newId().replaceAll("-", "").slice(0, 12);
    try {
      await apiRequest<{ session: { id: string } }>(
        "/sessions",
        token,
        { method: "POST", body: JSON.stringify({ session_id: sid, title: "New chat" }) },
        handleUnauthorized,
      );
      selectSession(sid);
      setState((prev) => ({ ...prev, messages: [] }));
      await refreshState(sid);
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not create chat");
    }
  };

  const handleSelectSession = async (sid: string) => {
    if (sid === activeSessionRef.current) return;
    setGlobalError("");
    selectSession(sid);
    setState((prev) => ({ ...prev, messages: [] }));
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
      setSessionError(sid, err instanceof Error ? err.message : "Could not rename chat");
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
      setPendingSubmissions((prev) => {
        if (!(sid in prev)) return prev;
        const copy = { ...prev };
        delete copy[sid];
        return copy;
      });
      setSessionError(sid, "");
      const remaining = state.sessions.filter((s) => s.id !== sid);
      const nextSid = sid === activeSessionId ? (remaining[0]?.id ?? null) : activeSessionId;
      selectSession(nextSid);
      if (sid === activeSessionId) {
        setState((prev) => ({ ...prev, messages: [] }));
      }
      await refreshState(nextSid);
    } catch (err) {
      setSessionError(sid, err instanceof Error ? err.message : "Could not delete chat");
    }
  };

  const handleClearSession = async () => {
    if (!token) return;
    const sid = activeSessionRef.current;
    try {
      await apiRequest(
        "/conversation/reset",
        token,
        { method: "POST", body: JSON.stringify({ session_id: sid }) },
        handleUnauthorized,
      );
      await refreshState(sid);
    } catch (err) {
      setSessionError(sid, err instanceof Error ? err.message : "Could not clear chat");
    }
  };

  const handleSend = async (prompt: string) => {
    if (!token) return;
    setGlobalError("");
    let sid = activeSessionRef.current;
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
        setGlobalError(err instanceof Error ? err.message : "Could not start chat session");
        return;
      }
    }
    if (pendingRef.current[sid]) return;

    const targetSid = sid;
    const taskId = newId();
    setSessionError(targetSid, "");
    setPendingSubmissions((prev) => ({
      ...prev,
      [targetSid]: { sessionId: targetSid, taskId, prompt },
    }));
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
            session_id: targetSid,
          }),
        },
        handleUnauthorized,
      );
      if (result.task.state === "failed" && result.task.message) {
        setSessionError(targetSid, result.task.message);
      }
      await refreshState(activeSessionRef.current ?? targetSid);
    } catch (err) {
      setSessionError(targetSid, err instanceof Error ? err.message : "Request failed");
    } finally {
      setPendingSubmissions((prev) => {
        if (prev[targetSid]?.taskId !== taskId) return prev;
        const copy = { ...prev };
        delete copy[targetSid];
        return copy;
      });
    }
  };

  const handleCancelTask = async (taskId: string) => {
    if (!token) return;
    try {
      await apiRequest(`/tasks/${encodeURIComponent(taskId)}/cancel`, token, { method: "POST" }, handleUnauthorized);
      setPendingSubmissions((prev) => {
        const next = { ...prev };
        let changed = false;
        for (const [sid, sub] of Object.entries(next)) {
          if (sub.taskId === taskId) {
            delete next[sid];
            changed = true;
          }
        }
        return changed ? next : prev;
      });
      await refreshState();
    } catch (err) {
      setSessionError(activeSessionRef.current, err instanceof Error ? err.message : "Cancel failed");
    }
  };

  const handleA2uiAction = async (action: A2uiAction) => {
    if (!token || actionBusy) return;
    const sid = activeSessionRef.current;
    setSessionError(sid, "");
    setGlobalError("");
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
          setSessionError(sid, res.task.message);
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
      } else if (action.name === "skill_proposal.decide") {
        const id = String(ctx.id || "");
        const approved = Boolean(ctx.approved);
        const install = ctx.install === undefined ? true : Boolean(ctx.install);
        await apiRequest(
          `/skills/proposals/${encodeURIComponent(id)}`,
          token,
          { method: "POST", body: JSON.stringify({ approved, install }) },
          handleUnauthorized,
        );
      }
      await refreshState();
    } catch (err) {
      setSessionError(sid, err instanceof Error ? err.message : "Action failed");
    } finally {
      setActionBusy(false);
    }
  };

  const handleUninstallSkill = async (proposalId: string) => {
    if (!token || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        `/skills/proposals/${encodeURIComponent(proposalId)}`,
        token,
        { method: "POST", body: JSON.stringify({ action: "uninstall" }) },
        handleUnauthorized,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not uninstall skill");
    } finally {
      setActionBusy(false);
    }
  };

  const handleCreateReminder = async (payload: {
    title: string;
    due_at: string;
    message: string;
    recurrence: string;
  }) => {
    if (!token) return;
    setActionBusy(true);
    try {
      await apiRequest(
        "/reminders",
        token,
        { method: "POST", body: JSON.stringify(payload) },
        handleUnauthorized,
      );
      await refreshState();
    } finally {
      setActionBusy(false);
    }
  };

  const handleCompleteReminder = async (id: string) => {
    if (!token || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        `/reminders/${encodeURIComponent(id)}/complete`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        handleUnauthorized,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not complete reminder");
    } finally {
      setActionBusy(false);
    }
  };

  const handleDismissReminder = async (id: string) => {
    if (!token || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        `/reminders/${encodeURIComponent(id)}/dismiss`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        handleUnauthorized,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not dismiss reminder");
    } finally {
      setActionBusy(false);
    }
  };

  const handleRunDueReminders = async () => {
    if (!token || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        "/reminders/run-due",
        token,
        { method: "POST", body: JSON.stringify({}) },
        handleUnauthorized,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not run due reminders");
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

  const handleIssueDeviceToken = async (label: string, expiryDays: number | null) => {
    if (!token || devicesBusy) return;
    setDevicesBusy(true);
    setDevicesError("");
    try {
      const payload: Record<string, unknown> = { label };
      if (expiryDays !== null) payload.expiry_days = expiryDays;
      const res = await apiRequest<IssuedDeviceTokenResponse>(
        "/tokens",
        token,
        { method: "POST", body: JSON.stringify(payload) },
        handleUnauthorized,
      );
      setIssuedDeviceToken(res);
      await refreshDevices();
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        setDevicesError(err instanceof Error ? err.message : "Could not issue device token");
      }
    } finally {
      setDevicesBusy(false);
    }
  };

  const handleRevokeDeviceToken = async (tokenId: string) => {
    if (!token || devicesBusy) return;
    setDevicesBusy(true);
    setDevicesError("");
    try {
      await apiRequest<RevokedDeviceTokenResponse>(
        `/tokens/${encodeURIComponent(tokenId)}/revoke`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        handleUnauthorized,
      );
      if (currentTokenId && tokenId === currentTokenId) {
        lock("Current device token was revoked.");
        return;
      }
      await refreshDevices();
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        setDevicesError(err instanceof Error ? err.message : "Could not revoke device token");
      }
    } finally {
      setDevicesBusy(false);
    }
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
  const currentPending = activeSessionId ? pendingSubmissions[activeSessionId] || null : null;
  const activeTask =
    (currentPending && state.tasks.find((t) => t.task_id === currentPending.taskId)) ||
    state.tasks.find(
      (t) => t.state === "running" && activeSessionId !== null && t.session_id === activeSessionId,
    ) ||
    null;
  const activeProgressText = activeTask ? taskProgress.get(activeTask.task_id) || null : null;
  const sessionApprovals = state.approvals.filter(
    (a) => !a.session_id || (activeSessionId !== null && a.session_id === activeSessionId),
  );
  const currentSessionError =
    (activeSessionId ? sessionErrors[activeSessionId] : "") || globalError;
  const currentSessionBusy = Boolean(currentPending) || Boolean(activeTask && activeTask.state === "running");
  const skillProposals = state.skill_proposals || [];
  const skills = state.skills || [];
  const reminders = state.reminders || [];
  const dueRemindersCount = reminders.filter((r) => r.due).length;
  const pendingReviewProposalsCount = state.proposals.length + skillProposals.length;
  const pendingCount = state.approvals.length + pendingReviewProposalsCount;

  const inspectorBody = (
    <div className="flex h-full flex-col bg-[#18191c] text-[#e3e5ea]">
      <div className="flex items-center justify-between border-b border-[#2b2d34] px-4 py-3 xl:hidden">
        <span className="text-xs font-bold uppercase tracking-wider text-[#9aa0aa]">
          Memory &amp; Review
        </span>
        <button
          type="button"
          onClick={() => setInspectorOpen(false)}
          aria-label="Close memory panel"
          className="rounded-lg p-1.5 text-[#9aa0aa] hover:bg-[#24262b] hover:text-[#e3e5ea] cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
      <div className="flex-1 overflow-y-auto p-4 space-y-5">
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

        <div className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h2 className="text-xs font-bold uppercase tracking-wider text-[#9aa0aa]">
              Skill Proposals
            </h2>
            <Badge tone={skillProposals.length > 0 ? "warn" : "neutral"}>
              {skillProposals.length}
            </Badge>
          </div>
          {skillProposals.length === 0 ? (
            <p className="text-xs text-[#727782]">No proposed candidate skills.</p>
          ) : (
            skillProposals.map((item) => (
              <A2uiSurfaceRenderer
                key={item.id}
                surface={skillProposalToA2uiSurface(item)}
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
                <li
                  key={`${i}-${fact.slice(0, 12)}`}
                  className="rounded-xl bg-[#1b1c1f] border border-[#2b2d34] px-3 py-2 break-words"
                >
                  {fact}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  );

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
        pendingProposalsCount={pendingReviewProposalsCount}
        pendingRemindersCount={reminders.length}
        dueRemindersCount={dueRemindersCount}
        factsCount={state.facts.length}
        activeDevicesCount={deviceTokens.filter((item) => item.active).length}
        onSelectTab={(tab) => {
          setActiveTab(tab);
          if (tab === "devices") refreshDevices();
        }}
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
                  ? "Memory & Skills"
                  : activeTab === "reminders"
                    ? "Reminders"
                    : activeTab === "devices"
                      ? "Paired Devices"
                      : "Approvals & Tasks"}
            </h1>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <PendingStatusPill
              approvalsCount={state.approvals.length}
              proposalsCount={pendingReviewProposalsCount}
              onClick={() => setActiveTab(state.approvals.length > 0 ? "activity" : "memory")}
            />
            <button
              type="button"
              onClick={() => setInspectorOpen((v) => !v)}
              aria-label="Toggle right panel"
              className="inline-flex items-center gap-1.5 rounded-xl border border-[#353841] bg-[#1b1c1f] px-2.5 py-1.5 text-xs text-[#9aa0aa] hover:text-[#e3e5ea] cursor-pointer"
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
            pendingOptimisticPrompt={currentPending?.prompt || null}
            activeTask={activeTask}
            activeProgressText={activeProgressText}
            approvals={sessionApprovals}
            proposals={state.proposals}
            skillProposals={skillProposals}
            busy={currentSessionBusy}
            error={currentSessionError}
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
            skillProposals={skillProposals}
            skills={skills}
            facts={state.facts}
            actionBusy={actionBusy}
            onA2uiAction={handleA2uiAction}
            onUninstallSkill={handleUninstallSkill}
          />
        )}

        {activeTab === "reminders" && (
          <RemindersView
            reminders={reminders}
            busy={actionBusy}
            onCreateReminder={handleCreateReminder}
            onCompleteReminder={handleCompleteReminder}
            onDismissReminder={handleDismissReminder}
            onRunDue={handleRunDueReminders}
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

        {activeTab === "devices" && (
          <DevicesView
            tokens={deviceTokens}
            authKind={authKind}
            currentTokenId={currentTokenId}
            loading={devicesLoading}
            busy={devicesBusy}
            error={devicesError}
            issuedToken={issuedDeviceToken}
            onDismissIssuedToken={() => setIssuedDeviceToken(null)}
            onIssueToken={handleIssueDeviceToken}
            onRevokeToken={handleRevokeDeviceToken}
            onRefresh={() => refreshDevices()}
          />
        )}
      </div>

      {/* Wide-screen Inspector Panel */}
      {inspectorOpen && (
        <aside className="hidden xl:flex w-80 shrink-0 flex-col border-l border-[#2b2d34] bg-[#18191c] overflow-hidden">
          {inspectorBody}
        </aside>
      )}

      {/* Mobile / Narrow Slide-over Inspector Drawer */}
      {inspectorOpen && (
        <div className="fixed inset-0 z-50 flex justify-end xl:hidden">
          <div className="fixed inset-0 bg-black/60 backdrop-blur-xs" onClick={() => setInspectorOpen(false)} />
          <div className="relative z-10 h-full w-80 max-w-[85vw] border-l border-[#2b2d34] bg-[#18191c] shadow-2xl">
            {inspectorBody}
          </div>
        </div>
      )}
    </div>
  );
}
