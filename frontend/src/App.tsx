import * as React from "react";
import { Link2, Menu, PanelRightClose, PanelRightOpen, WifiOff, X } from "lucide-react";
import type { A2uiAction } from "@/a2ui/types";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { approvalToA2uiSurface, factProposalToA2uiSurface, skillProposalToA2uiSurface } from "@/a2ui/adapters";
import { ActivityView } from "@/components/ActivityView";
import { ChatView, PendingStatusPill } from "@/components/ChatView";
import { DevicesView } from "@/components/DevicesView";
import { MemoryView } from "@/components/MemoryView";
import { PairRealmView, type PairSubmitPayload } from "@/components/PairRealmView";
import { RemindersView } from "@/components/RemindersView";
import { Sidebar, type NavTab } from "@/components/Sidebar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  ApiError,
  apiRequest,
  clearStoredTokens,
  contrastColor,
  formatProgress,
  newId,
  normalizeRealmUrl,
  publicApiRequest,
  readStoredToken,
} from "@/lib/api";
import {
  clearStoredRealms,
  getStoredActiveRealmId,
  listStoredRealms,
  removeStoredRealm,
  saveStoredRealm,
  setStoredActiveRealmId,
} from "@/lib/realmStore";
import type {
  DeviceTokenInfo,
  DeviceTokensResponse,
  IssuedDeviceTokenResponse,
  PaimonState,
  PairCodeResponse,
  PairRealmResponse,
  PublicRealmInfo,
  RealmInfo,
  RevokedDeviceTokenResponse,
  StoredRealmProfile,
  TaskEvent,
} from "@/lib/types";

const ACTIVE_SESSION_STORAGE_KEY = "paimon-active-session";

const EMPTY_STATE: PaimonState = {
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
};

interface PendingSubmission {
  sessionId: string;
  taskId: string;
  prompt: string;
}

function readRealmSessionId(realmId: string | null): string | null {
  if (!realmId) return null;
  try {
    return sessionStorage.getItem(`${ACTIVE_SESSION_STORAGE_KEY}:${realmId}`) || null;
  } catch {
    return null;
  }
}

function writeRealmSessionId(realmId: string | null, sid: string | null): void {
  if (!realmId) return;
  try {
    if (sid) sessionStorage.setItem(`${ACTIVE_SESSION_STORAGE_KEY}:${realmId}`, sid);
    else sessionStorage.removeItem(`${ACTIVE_SESSION_STORAGE_KEY}:${realmId}`);
  } catch {
    // ignore
  }
}

export function App() {
  const [booting, setBooting] = React.useState(true);
  const [realms, setRealms] = React.useState<StoredRealmProfile[]>([]);
  const [activeRealmId, setActiveRealmId] = React.useState<string | null>(null);
  const [realm, setRealm] = React.useState<RealmInfo | null>(null);

  const [pairModalOpen, setPairModalOpen] = React.useState(false);
  const [pairSuggestedUrl, setPairSuggestedUrl] = React.useState("");
  const [editingRealm, setEditingRealm] = React.useState<StoredRealmProfile | null>(null);
  const [pairBusy, setPairBusy] = React.useState(false);
  const [pairError, setPairError] = React.useState("");

  const [state, setState] = React.useState<PaimonState>(EMPTY_STATE);
  const [activeSessionId, setActiveSessionId] = React.useState<string | null>(null);
  const [activeTab, setActiveTab] = React.useState<NavTab>("chat");
  const [sidebarOpen, setSidebarOpen] = React.useState(false);
  const [inspectorOpen, setInspectorOpen] = React.useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 1280 : true,
  );
  const [connected, setConnected] = React.useState(false);
  const [connectionHint, setConnectionHint] = React.useState("");

  const [actionBusy, setActionBusy] = React.useState(false);
  const [targetRealm, setTargetRealm] = React.useState<string>("personal");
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
  const [pairCodeResult, setPairCodeResult] = React.useState<PairCodeResponse | null>(null);

  const activeRealm = React.useMemo(
    () => realms.find((item) => item.realmId === activeRealmId) || null,
    [realms, activeRealmId],
  );
  const token = activeRealm?.token || "";
  const activeRealmUrl = activeRealm?.url || "";

  const activeRealmRef = React.useRef<StoredRealmProfile | null>(activeRealm);
  activeRealmRef.current = activeRealm;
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

  const applyRealmTheme = React.useCallback((label: string, color?: string) => {
    document.title = label ? `Paimon · ${label}` : "Paimon";
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta && color) meta.setAttribute("content", color);
  }, []);

  const handleRealmUnauthorized = React.useCallback((targetRealm?: StoredRealmProfile | null) => {
    const profile = targetRealm ?? activeRealmRef.current;
    setConnected(false);
    if (profile) {
      setEditingRealm(profile);
      setPairSuggestedUrl(profile.url);
      setPairError(
        `Authentication for ${profile.label || profile.name} was rejected or revoked. Re-pair or enter a fresh pairing code.`,
      );
      setPairModalOpen(true);
    } else {
      setPairError("Authentication expired or invalid. Pair again to continue.");
    }
  }, []);

  const selectSession = React.useCallback((sid: string | null) => {
    setActiveSessionId(sid);
    activeSessionRef.current = sid;
    writeRealmSessionId(activeRealmRef.current?.realmId ?? null, sid);
  }, []);

  const refreshState = React.useCallback(
    async (explicitSessionId?: string | null, overrideRealm?: StoredRealmProfile | null) => {
      const target = overrideRealm ?? activeRealmRef.current;
      if (!target || !target.token) return;
      const targetRealmId = target.realmId;
      const requestedSid = explicitSessionId !== undefined ? explicitSessionId : activeSessionRef.current;
      const query = requestedSid ? `?session_id=${encodeURIComponent(requestedSid)}` : "";
      try {
        const next = await apiRequest<PaimonState>(
          `/state${query}`,
          target.token,
          {},
          () => handleRealmUnauthorized(target),
          target.url,
        );
        if (activeRealmRef.current?.realmId !== targetRealmId) return;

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
          selectSession(next.sessions[0].id);
        }

        const running = (next.tasks || []).filter((t) => t.state === "running");
        if (running.length > 0) {
          const entries = await Promise.all(
            running.map(async (task) => {
              try {
                const ev = await apiRequest<{ events: TaskEvent[] }>(
                  `/tasks/${encodeURIComponent(task.task_id)}/events`,
                  target.token,
                  {},
                  () => handleRealmUnauthorized(target),
                  target.url,
                );
                return [task.task_id, formatProgress(ev.events, task.created_at).message] as const;
              } catch {
                return [task.task_id, "Running…"] as const;
              }
            }),
          );
          if (activeRealmRef.current?.realmId === targetRealmId) {
            setTaskProgress(new Map(entries));
          }
        } else {
          setTaskProgress(new Map());
        }
        setConnected(true);
        setConnectionHint("");
      } catch (err) {
        if (activeRealmRef.current?.realmId !== targetRealmId) return;
        if (err instanceof ApiError && err.status === 401) return;
        setConnected(false);
        setConnectionHint(
          err instanceof Error
            ? `Cannot reach ${target.label || target.name} (${target.url}): ${err.message}`
            : `Cannot reach ${target.label || target.name}`,
        );
      }
    },
    [handleRealmUnauthorized, selectSession],
  );

  const refreshDevices = React.useCallback(
    async (overrideRealm?: StoredRealmProfile | null) => {
      const target = overrideRealm ?? activeRealmRef.current;
      if (!target || !target.token) return;
      const targetRealmId = target.realmId;
      setDevicesLoading(true);
      try {
        const res = await apiRequest<DeviceTokensResponse>(
          "/devices",
          target.token,
          {},
          () => handleRealmUnauthorized(target),
          target.url,
        );
        if (activeRealmRef.current?.realmId !== targetRealmId) return;
        setDeviceTokens(res.tokens || []);
        setAuthKind(res.auth_kind || "bootstrap");
        setCurrentTokenId(res.current_token_id ?? null);
        setDevicesError("");
      } catch (err) {
        if (activeRealmRef.current?.realmId !== targetRealmId) return;
        if (err instanceof ApiError && err.status === 401) return;
        setDevicesError(err instanceof Error ? err.message : "Could not load device tokens");
      } finally {
        if (activeRealmRef.current?.realmId === targetRealmId) {
          setDevicesLoading(false);
        }
      }
    },
    [handleRealmUnauthorized],
  );

  const connectRealm = React.useCallback(
    async (profile: StoredRealmProfile) => {
      setActiveRealmId(profile.realmId);
      setStoredActiveRealmId(profile.realmId);
      activeRealmRef.current = profile;

      const restoredSid = readRealmSessionId(profile.realmId);
      setActiveSessionId(restoredSid);
      activeSessionRef.current = restoredSid;

      setState(EMPTY_STATE);
      setPendingSubmissions({});
      setSessionErrors({});
      setGlobalError("");
      setTaskProgress(new Map());
      setDeviceTokens([]);
      setCurrentTokenId(profile.deviceId ?? null);
      setIssuedDeviceToken(null);
      setPairCodeResult(null);
      setDevicesError("");
      setConnectionHint("");
      setTargetRealm(profile.name || "personal");

      setRealm({
        realm_id: profile.realmId,
        realm: profile.name,
        label: profile.label,
        color: profile.color,
        links: [],
        notice: profile.notice,
      });
      applyRealmTheme(profile.label || profile.name, profile.color);

      try {
        const info = await apiRequest<RealmInfo>(
          "/realm",
          profile.token,
          {},
          () => handleRealmUnauthorized(profile),
          profile.url,
        );
        if (activeRealmRef.current?.realmId !== profile.realmId) return;
        setRealm(info);
        applyRealmTheme(info.label || info.realm, info.color);

        const updatedProfile: StoredRealmProfile = {
          ...profile,
          name: info.realm || profile.name,
          label: info.label || info.realm || profile.label,
          color: info.color || profile.color,
          notice: info.notice ?? profile.notice,
          updatedAt: new Date().toISOString(),
        };
        if (
          updatedProfile.label !== profile.label ||
          updatedProfile.color !== profile.color ||
          updatedProfile.notice !== profile.notice
        ) {
          await saveStoredRealm(updatedProfile);
          setRealms((prev) =>
            prev.map((item) => (item.realmId === updatedProfile.realmId ? updatedProfile : item)),
          );
          activeRealmRef.current = updatedProfile;
        }

        await Promise.all([
          refreshState(restoredSid, updatedProfile),
          refreshDevices(updatedProfile),
        ]);
      } catch (err) {
        if (activeRealmRef.current?.realmId !== profile.realmId) return;
        if (err instanceof ApiError && err.status === 401) return;
        setConnected(false);
        setConnectionHint(
          err instanceof Error
            ? `Cannot reach ${profile.label || profile.name} (${profile.url}): ${err.message}`
            : `Cannot reach ${profile.label || profile.name}`,
        );
      }
    },
    [applyRealmTheme, handleRealmUnauthorized, refreshDevices, refreshState],
  );

  React.useEffect(() => {
    let cancelled = false;
    const bootstrap = async () => {
      try {
        const stored = await listStoredRealms();
        if (cancelled) return;

        if (stored.length > 0) {
          setRealms(stored);
          const preferredId = getStoredActiveRealmId();
          const target = stored.find((r) => r.realmId === preferredId) || stored[0];
          await connectRealm(target);
          return;
        }

        // Backwards-compatible migration from single-origin token storage if present
        const legacy = readStoredToken();
        if (legacy.token && typeof window !== "undefined" && window.location.protocol !== "file:") {
          const originUrl = normalizeRealmUrl(window.location.origin);
          if (originUrl) {
            try {
              const [realmMeta, publicMeta] = await Promise.all([
                apiRequest<RealmInfo>("/realm", legacy.token, {}, undefined, originUrl),
                publicApiRequest<PublicRealmInfo>(originUrl, "/info").catch(() => null),
              ]);
              if (cancelled) return;
              const now = new Date().toISOString();
              const migrated: StoredRealmProfile = {
                realmId: publicMeta?.realm_id || realmMeta.realm_id || realmMeta.realm,
                name: realmMeta.realm,
                label: realmMeta.label || realmMeta.realm,
                color: realmMeta.color || "#1f5fbf",
                url: originUrl,
                token: legacy.token,
                notice: realmMeta.notice || "",
                addedAt: now,
                updatedAt: now,
              };
              await saveStoredRealm(migrated);
              if (cancelled) return;
              setRealms([migrated]);
              await connectRealm(migrated);
              return;
            } catch {
              clearStoredTokens();
            }
          }
        }

        // Option B / Relay hint: if served by a realm origin or /r/<realm> relay path, pre-fill its URL
        if (typeof window !== "undefined" && window.location.protocol !== "file:") {
          const originUrl = normalizeRealmUrl(window.location.origin);
          const relayMatch = /^(\/r\/[a-z0-9][a-z0-9_-]*)\/?$/i.exec(window.location.pathname);
          const candidateUrl = relayMatch
            ? normalizeRealmUrl(`${window.location.origin}${relayMatch[1]}`)
            : originUrl;
          if (candidateUrl) {
            const probe = await publicApiRequest<PublicRealmInfo>(candidateUrl, "/info").catch(() => null);
            if (!cancelled && probe) {
              setPairSuggestedUrl(candidateUrl);
            } else if (!cancelled && relayMatch && originUrl && candidateUrl !== originUrl) {
              const fallbackProbe = await publicApiRequest<PublicRealmInfo>(originUrl, "/info").catch(() => null);
              if (!cancelled && fallbackProbe) {
                setPairSuggestedUrl(originUrl);
              }
            }
          }
        }
      } finally {
        if (!cancelled) setBooting(false);
      }
    };
    void bootstrap();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  React.useEffect(() => {
    if (!activeRealm || !activeRealm.token) return;
    const timer = window.setInterval(() => {
      void refreshState();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [activeRealm, refreshState]);

  React.useEffect(() => {
    if (typeof window !== "undefined" && window.isSecureContext && "serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }, []);

  const handleSelectRealm = React.useCallback(
    (realmId: string) => {
      if (realmId === activeRealmRef.current?.realmId) return;
      const target = realms.find((r) => r.realmId === realmId);
      if (!target) return;
      setPairModalOpen(false);
      setEditingRealm(null);
      setPairError("");
      void connectRealm(target);
    },
    [connectRealm, realms],
  );

  const handleSubmitPair = async (payload: PairSubmitPayload) => {
    const cleanUrl = normalizeRealmUrl(payload.url);
    if (!cleanUrl) {
      throw new Error("Enter a valid https:// or loopback http:// realm URL.");
    }
    setPairBusy(true);
    setPairError("");
    try {
      const now = new Date().toISOString();
      let profile: StoredRealmProfile;

      if (payload.mode === "token") {
        const [realmMeta, publicMeta, devicesMeta] = await Promise.all([
          apiRequest<RealmInfo>("/realm", payload.credential, {}, undefined, cleanUrl),
          publicApiRequest<PublicRealmInfo>(cleanUrl, "/info").catch(() => null),
          apiRequest<DeviceTokensResponse>("/devices", payload.credential, {}, undefined, cleanUrl).catch(() => null),
        ]);
        const realmId = publicMeta?.realm_id || realmMeta.realm_id || realmMeta.realm;
        if (payload.existingRealm && payload.existingRealm.realmId !== realmId) {
          throw new Error(
            `That URL belongs to '${realmMeta.label || realmMeta.realm}' (${realmId}), not '${payload.existingRealm.label}'. Pair it as a new realm instead.`,
          );
        }
        const existing = realms.find((r) => r.realmId === realmId) || payload.existingRealm;
        profile = {
          realmId,
          name: realmMeta.realm,
          label: realmMeta.label || realmMeta.realm,
          color: realmMeta.color || "#1f5fbf",
          url: cleanUrl,
          token: payload.credential,
          notice: realmMeta.notice || "",
          deviceId: devicesMeta?.current_token_id ?? existing?.deviceId ?? null,
          addedAt: existing?.addedAt || now,
          updatedAt: now,
        };
      } else {
        const body: Record<string, unknown> = {
          label: payload.label,
          expiry_days: 90,
        };
        if (payload.credential.startsWith("pair_")) {
          body.code = payload.credential;
        } else {
          body.bootstrap_token = payload.credential;
          body.code = payload.credential;
        }
        const paired = await publicApiRequest<PairRealmResponse>(cleanUrl, "/pair", {
          method: "POST",
          body: JSON.stringify(body),
        });
        const realmId = paired.realm_id || paired.realm;
        if (payload.existingRealm && payload.existingRealm.realmId !== realmId) {
          throw new Error(
            `That URL belongs to '${paired.label || paired.realm}' (${realmId}), not '${payload.existingRealm.label}'. Pair it as a new realm instead.`,
          );
        }
        const existing = realms.find((r) => r.realmId === realmId) || payload.existingRealm;
        profile = {
          realmId,
          name: paired.realm,
          label: paired.label || paired.realm,
          color: paired.color || "#1f5fbf",
          url: cleanUrl,
          token: paired.token,
          notice: paired.notice || "",
          deviceId: paired.device?.id ?? null,
          addedAt: existing?.addedAt || now,
          updatedAt: now,
        };
      }

      await saveStoredRealm(profile);
      const nextRealms = await listStoredRealms();
      setRealms(nextRealms);
      setPairModalOpen(false);
      setEditingRealm(null);
      setPairSuggestedUrl("");
      setPairError("");
      await connectRealm(profile);
    } finally {
      setPairBusy(false);
    }
  };

  const handleTryReuseToken = async (targetRealm: StoredRealmProfile, newUrl: string): Promise<boolean> => {
    const cleanUrl = normalizeRealmUrl(newUrl);
    if (!cleanUrl || !targetRealm.token) return false;
    setPairBusy(true);
    setPairError("");
    try {
      const [realmMeta, publicMeta] = await Promise.all([
        apiRequest<RealmInfo>("/realm", targetRealm.token, {}, undefined, cleanUrl),
        publicApiRequest<PublicRealmInfo>(cleanUrl, "/info").catch(() => null),
      ]);
      const resolvedId = publicMeta?.realm_id || realmMeta.realm_id || realmMeta.realm;
      if (targetRealm.realmId && resolvedId !== targetRealm.realmId) {
        setPairError(
          `That URL belongs to '${realmMeta.label || realmMeta.realm}' (${resolvedId}), not '${targetRealm.label}'.`,
        );
        return false;
      }
      const updated: StoredRealmProfile = {
        ...targetRealm,
        url: cleanUrl,
        name: realmMeta.realm || targetRealm.name,
        label: realmMeta.label || realmMeta.realm || targetRealm.label,
        color: realmMeta.color || targetRealm.color,
        notice: realmMeta.notice ?? targetRealm.notice,
        updatedAt: new Date().toISOString(),
      };
      await saveStoredRealm(updated);
      const nextRealms = await listStoredRealms();
      setRealms(nextRealms);
      setPairModalOpen(false);
      setEditingRealm(null);
      await connectRealm(updated);
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        return false;
      }
      setPairError(err instanceof Error ? err.message : "Could not reach the updated realm URL.");
      return false;
    } finally {
      setPairBusy(false);
    }
  };

  const handleRemoveRealm = async (realmId: string) => {
    await removeStoredRealm(realmId);
    const nextRealms = await listStoredRealms();
    setRealms(nextRealms);
    if (activeRealmRef.current?.realmId === realmId) {
      if (nextRealms.length > 0) {
        await connectRealm(nextRealms[0]);
      } else {
        setActiveRealmId(null);
        setStoredActiveRealmId(null);
        setRealm(null);
        setState(EMPTY_STATE);
        setConnected(false);
        setDeviceTokens([]);
        applyRealmTheme("", undefined);
      }
    }
  };

  const handleLockAll = async () => {
    clearStoredTokens();
    await clearStoredRealms();
    setRealms([]);
    setActiveRealmId(null);
    setRealm(null);
    setState(EMPTY_STATE);
    setConnected(false);
    setPendingSubmissions({});
    setSessionErrors({});
    setGlobalError("");
    setDeviceTokens([]);
    setCurrentTokenId(null);
    setIssuedDeviceToken(null);
    setPairCodeResult(null);
    setDevicesError("");
    setPairModalOpen(false);
    setEditingRealm(null);
    setPairError("");
    applyRealmTheme("", undefined);
  };

  const handleNewChat = async () => {
    if (!token || !activeRealm) return;
    setGlobalError("");
    const sid = newId().replaceAll("-", "").slice(0, 12);
    try {
      await apiRequest<{ session: { id: string } }>(
        "/sessions",
        token,
        { method: "POST", body: JSON.stringify({ session_id: sid, title: "New chat" }) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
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
    if (!token || !activeRealm) return;
    try {
      await apiRequest(
        `/sessions/${encodeURIComponent(sid)}/rename`,
        token,
        { method: "POST", body: JSON.stringify({ title }) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      await refreshState();
    } catch (err) {
      setSessionError(sid, err instanceof Error ? err.message : "Could not rename chat");
    }
  };

  const handleDeleteSession = async (sid: string) => {
    if (!token || !activeRealm) return;
    try {
      await apiRequest(
        `/sessions/${encodeURIComponent(sid)}/delete`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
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
    if (!token || !activeRealm) return;
    const sid = activeSessionRef.current;
    try {
      await apiRequest(
        "/conversation/reset",
        token,
        { method: "POST", body: JSON.stringify({ session_id: sid }) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      await refreshState(sid);
    } catch (err) {
      setSessionError(sid, err instanceof Error ? err.message : "Could not clear chat");
    }
  };

  const handleSend = async (prompt: string) => {
    if (!token || !activeRealm) return;
    const requestRealm = activeRealm;
    setGlobalError("");
    let sid = activeSessionRef.current;
    if (!sid) {
      sid = newId().replaceAll("-", "").slice(0, 12);
      try {
        await apiRequest(
          "/sessions",
          token,
          { method: "POST", body: JSON.stringify({ session_id: sid, title: "New chat" }) },
          () => handleRealmUnauthorized(requestRealm),
          requestRealm.url,
        );
        if (activeRealmRef.current?.realmId !== requestRealm.realmId) return;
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
      const homeName = realm?.realm || requestRealm.name || "personal";
      const requestBody: Record<string, unknown> = {
        task_id: taskId,
        prompt,
        realm: homeName,
        session_id: targetSid,
      };
      if (targetRealm && targetRealm !== homeName) {
        requestBody.target_realm = targetRealm;
      }
      const result = await apiRequest<{ task: { state: string; message?: string } }>(
        "/tasks",
        token,
        {
          method: "POST",
          body: JSON.stringify(requestBody),
        },
        () => handleRealmUnauthorized(requestRealm),
        requestRealm.url,
      );
      if (activeRealmRef.current?.realmId !== requestRealm.realmId) return;
      if (result.task.state === "failed" && result.task.message) {
        setSessionError(targetSid, result.task.message);
      } else if (result.task.state === "complete" && targetRealm && targetRealm !== homeName && result.task.message) {
        setSessionError(targetSid, result.task.message);
      }
      await refreshState(activeSessionRef.current ?? targetSid, requestRealm);
    } catch (err) {
      if (activeRealmRef.current?.realmId === requestRealm.realmId) {
        setSessionError(targetSid, err instanceof Error ? err.message : "Request failed");
      }
    } finally {
      if (activeRealmRef.current?.realmId === requestRealm.realmId) {
        setPendingSubmissions((prev) => {
          if (prev[targetSid]?.taskId !== taskId) return prev;
          const copy = { ...prev };
          delete copy[targetSid];
          return copy;
        });
      }
    }
  };

  const handleCancelTask = async (taskId: string) => {
    if (!token || !activeRealm) return;
    try {
      await apiRequest(
        `/tasks/${encodeURIComponent(taskId)}/cancel`,
        token,
        { method: "POST" },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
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
    if (!token || !activeRealm || actionBusy) return;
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
          () => handleRealmUnauthorized(activeRealm),
          activeRealmUrl,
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
          () => handleRealmUnauthorized(activeRealm),
          activeRealmUrl,
        );
      } else if (action.name === "skill_proposal.decide") {
        const id = String(ctx.id || "");
        const approved = Boolean(ctx.approved);
        const install = ctx.install === undefined ? true : Boolean(ctx.install);
        await apiRequest(
          `/skills/proposals/${encodeURIComponent(id)}`,
          token,
          { method: "POST", body: JSON.stringify({ approved, install }) },
          () => handleRealmUnauthorized(activeRealm),
          activeRealmUrl,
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
    if (!token || !activeRealm || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        `/skills/proposals/${encodeURIComponent(proposalId)}`,
        token,
        { method: "POST", body: JSON.stringify({ action: "uninstall" }) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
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
    if (!token || !activeRealm) return;
    setActionBusy(true);
    try {
      await apiRequest(
        "/reminders",
        token,
        { method: "POST", body: JSON.stringify(payload) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      await refreshState();
    } finally {
      setActionBusy(false);
    }
  };

  const handleCompleteReminder = async (id: string) => {
    if (!token || !activeRealm || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        `/reminders/${encodeURIComponent(id)}/complete`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not complete reminder");
    } finally {
      setActionBusy(false);
    }
  };

  const handleDismissReminder = async (id: string) => {
    if (!token || !activeRealm || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        `/reminders/${encodeURIComponent(id)}/dismiss`,
        token,
        { method: "POST", body: JSON.stringify({}) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not dismiss reminder");
    } finally {
      setActionBusy(false);
    }
  };

  const handleRunDueReminders = async () => {
    if (!token || !activeRealm || actionBusy) return;
    setActionBusy(true);
    try {
      await apiRequest(
        "/reminders/run-due",
        token,
        { method: "POST", body: JSON.stringify({}) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      await refreshState();
    } catch (err) {
      setGlobalError(err instanceof Error ? err.message : "Could not run due reminders");
    } finally {
      setActionBusy(false);
    }
  };

  const handleLoadTaskEvents = async (taskId: string) => {
    if (!activeRealm) return [];
    const res = await apiRequest<{ events: TaskEvent[] }>(
      `/tasks/${encodeURIComponent(taskId)}/events`,
      token,
      {},
      () => handleRealmUnauthorized(activeRealm),
      activeRealmUrl,
    );
    return res.events || [];
  };

  const handleIssueDeviceToken = async (label: string, expiryDays: number | null) => {
    if (!token || !activeRealm || devicesBusy) return;
    setDevicesBusy(true);
    setDevicesError("");
    try {
      const payload: Record<string, unknown> = { label };
      if (expiryDays !== null) payload.expiry_days = expiryDays;
      const res = await apiRequest<IssuedDeviceTokenResponse>(
        "/tokens",
        token,
        { method: "POST", body: JSON.stringify(payload) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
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

  const handleCreatePairCode = async (label: string, expiryDays: number | null) => {
    if (!token || !activeRealm || devicesBusy) return;
    setDevicesBusy(true);
    setDevicesError("");
    try {
      const payload: Record<string, unknown> = { label, ttl_seconds: 300 };
      if (expiryDays !== null) payload.expiry_days = expiryDays;
      const res = await apiRequest<PairCodeResponse>(
        "/pair-codes",
        token,
        { method: "POST", body: JSON.stringify(payload) },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      setPairCodeResult(res);
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        setDevicesError(err instanceof Error ? err.message : "Could not generate pairing code");
      }
    } finally {
      setDevicesBusy(false);
    }
  };

  const handleRevokeDeviceToken = async (tokenId: string) => {
    if (!token || !activeRealm || devicesBusy) return;
    setDevicesBusy(true);
    setDevicesError("");
    try {
      await apiRequest<RevokedDeviceTokenResponse>(
        `/devices/${encodeURIComponent(tokenId)}`,
        token,
        { method: "DELETE" },
        () => handleRealmUnauthorized(activeRealm),
        activeRealmUrl,
      );
      if (currentTokenId && tokenId === currentTokenId) {
        handleRealmUnauthorized(activeRealm);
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

  if (booting) {
    return (
      <div className="min-h-full flex items-center justify-center bg-[#131314] text-sm text-[#9aa0aa]">
        Loading Paimon shell…
      </div>
    );
  }

  if (!activeRealm) {
    return (
      <PairRealmView
        suggestedUrl={pairSuggestedUrl}
        initialError={pairError}
        busy={pairBusy}
        onSubmitPair={handleSubmitPair}
      />
    );
  }

  const realmLabel = realm?.label || activeRealm.label || realm?.realm || activeRealm.name || "personal";
  const realmColor = realm?.color || activeRealm.color || "#1f5fbf";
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
  const crossRealm = state.cross_realm;
  const peerRealms = crossRealm?.peers || [];
  const coordinatorEnabled = Boolean(crossRealm?.coordinator_enabled);
  const homeRealmName = realm?.realm || activeRealm.name || "personal";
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
        realms={realms}
        activeRealmId={activeRealmId}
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
        onSelectRealm={handleSelectRealm}
        onOpenPairModal={(suggested) => {
          setEditingRealm(null);
          setPairSuggestedUrl(suggested || "");
          setPairError("");
          setPairModalOpen(true);
        }}
        onOpenRepairModal={(target) => {
          setEditingRealm(target);
          setPairSuggestedUrl(target.url);
          setPairError("");
          setPairModalOpen(true);
        }}
        onRemoveRealm={(realmId) => void handleRemoveRealm(realmId)}
        onSelectTab={(tab) => {
          setActiveTab(tab);
          if (tab === "devices") void refreshDevices();
        }}
        onNewChat={handleNewChat}
        onSelectSession={handleSelectSession}
        onRenameSession={handleRenameSession}
        onDeleteSession={handleDeleteSession}
        onLock={() => void handleLockAll()}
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

        {!connected && connectionHint && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#6e5c2b] bg-[#2a2414] px-4 py-2 text-xs text-[#fde7a3]">
            <span className="flex items-center gap-2 min-w-0">
              <WifiOff className="h-3.5 w-3.5 shrink-0" />
              <span className="truncate">{connectionHint}</span>
            </span>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                setEditingRealm(activeRealm);
                setPairSuggestedUrl(activeRealm.url);
                setPairError("");
                setPairModalOpen(true);
              }}
            >
              <Link2 className="h-3.5 w-3.5" />
              <span>Update URL / Re-pair</span>
            </Button>
          </div>
        )}

        {/* Active View */}
        {activeTab === "chat" && (
          <ChatView
            realmName={homeRealmName}
            realmLabel={realmLabel}
            realmNotice={realm?.notice || ""}
            peerRealms={peerRealms}
            coordinatorEnabled={coordinatorEnabled}
            targetRealm={targetRealm || homeRealmName}
            onChangeTargetRealm={setTargetRealm}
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
            realmUrl={activeRealmUrl}
            realmLabel={realmLabel}
            tokens={deviceTokens}
            authKind={authKind}
            currentTokenId={currentTokenId}
            loading={devicesLoading}
            busy={devicesBusy}
            error={devicesError}
            issuedToken={issuedDeviceToken}
            pairCodeResult={pairCodeResult}
            onDismissIssuedToken={() => setIssuedDeviceToken(null)}
            onDismissPairCode={() => setPairCodeResult(null)}
            onIssueToken={handleIssueDeviceToken}
            onCreatePairCode={handleCreatePairCode}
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

      {pairModalOpen && (
        <PairRealmView
          modal
          editingRealm={editingRealm}
          suggestedUrl={pairSuggestedUrl}
          initialError={pairError}
          busy={pairBusy}
          onClose={() => {
            setPairModalOpen(false);
            setEditingRealm(null);
            setPairError("");
          }}
          onSubmitPair={handleSubmitPair}
          onTryReuseToken={handleTryReuseToken}
        />
      )}
    </div>
  );
}
