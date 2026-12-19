import * as React from "react";
import {
  Activity,
  Bell,
  Brain,
  Check,
  ChevronDown,
  Link2,
  Lock,
  MessageSquare,
  Pencil,
  Plus,
  ShieldCheck,
  Smartphone,
  Trash2,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { normalizeRealmUrl } from "@/lib/api";
import type { RealmInfo, SessionSummary, StoredRealmProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

export type NavTab = "chat" | "memory" | "reminders" | "activity" | "devices";

interface SidebarProps {
  open: boolean;
  onClose: () => void;
  realm: RealmInfo | null;
  realms: StoredRealmProfile[];
  activeRealmId: string | null;
  connected: boolean;
  sessions: SessionSummary[];
  activeSessionId: string | null;
  activeTab: NavTab;
  pendingApprovalsCount: number;
  pendingProposalsCount: number;
  pendingRemindersCount: number;
  dueRemindersCount: number;
  factsCount: number;
  activeDevicesCount?: number;
  onSelectRealm: (realmId: string) => void;
  onOpenPairModal: (suggestedUrl?: string) => void;
  onOpenRepairModal: (realm: StoredRealmProfile) => void;
  onRemoveRealm: (realmId: string) => void;
  onSelectTab: (tab: NavTab) => void;
  onNewChat: () => void;
  onSelectSession: (sessionId: string) => void;
  onRenameSession: (sessionId: string, title: string) => void;
  onDeleteSession: (sessionId: string) => void;
  onLock: () => void;
}

export function Sidebar({
  open,
  onClose,
  realm,
  realms,
  activeRealmId,
  connected,
  sessions,
  activeSessionId,
  activeTab,
  pendingApprovalsCount,
  pendingProposalsCount,
  pendingRemindersCount,
  dueRemindersCount,
  factsCount,
  activeDevicesCount = 0,
  onSelectRealm,
  onOpenPairModal,
  onOpenRepairModal,
  onRemoveRealm,
  onSelectTab,
  onNewChat,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onLock,
}: SidebarProps) {
  const [editingId, setEditingId] = React.useState<string | null>(null);
  const [draftTitle, setDraftTitle] = React.useState("");
  const [switcherOpen, setSwitcherOpen] = React.useState(true);

  const activeProfile = realms.find((r) => r.realmId === activeRealmId) || null;
  const label = realm?.label || activeProfile?.label || realm?.realm || activeProfile?.name || "Realm";
  const realmColor = realm?.color || activeProfile?.color || "#1f5fbf";

  const unpairedSuggestedLinks = React.useMemo(() => {
    const pairedUrls = new Set(realms.map((r) => normalizeRealmUrl(r.url)));
    return (realm?.links || []).filter((link) => {
      const clean = normalizeRealmUrl(link.url);
      return clean && !pairedUrls.has(clean);
    });
  }, [realm, realms]);

  const startRename = (s: SessionSummary, e: React.MouseEvent) => {
    e.stopPropagation();
    setEditingId(s.id);
    setDraftTitle(s.title);
  };

  const commitRename = (sessionId: string) => {
    const trimmed = draftTitle.trim();
    if (trimmed) onRenameSession(sessionId, trimmed);
    setEditingId(null);
  };

  const content = (
    <aside className="flex h-full w-72 flex-col border-r border-[#2b2d34] bg-[#18191c] text-[#e3e5ea]">
      {/* Brand + Realm */}
      <div className="flex items-center justify-between gap-2 border-b border-[#2b2d34] px-4 py-3.5">
        <div className="flex items-center gap-2.5 min-w-0">
          <div className="h-9 w-9 shrink-0 rounded-xl bg-gradient-to-br from-[#86edca] to-[#359c85] text-[#07221b] font-black text-base grid place-items-center">
            P
          </div>
          <div className="min-w-0">
            <div className="text-sm font-semibold tracking-tight truncate">Paimon</div>
            <div className="flex items-center gap-1.5 text-[11px] text-[#9aa0aa]">
              <span
                className="inline-block h-2 w-2 rounded-full shrink-0"
                style={{ backgroundColor: realmColor }}
              />
              <span className="truncate">{label}</span>
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close sidebar"
          className="lg:hidden rounded-lg p-1.5 text-[#9aa0aa] hover:bg-[#24262b] hover:text-[#e3e5ea] cursor-pointer"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Multi-Realm Switcher */}
      <div className="border-b border-[#2b2d34] px-3 py-2">
        <button
          type="button"
          onClick={() => setSwitcherOpen((v) => !v)}
          className="w-full flex items-center justify-between rounded-xl px-2.5 py-1.5 text-xs text-[#c4c7cf] hover:bg-[#24262b] cursor-pointer"
        >
          <span>Realms ({realms.length})</span>
          <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", switcherOpen && "rotate-180")} />
        </button>
        {switcherOpen && (
          <div className="mt-1 space-y-1 pl-0.5">
            {realms.map((item) => {
              const isActive = item.realmId === activeRealmId;
              return (
                <div
                  key={item.realmId}
                  onClick={() => {
                    onSelectRealm(item.realmId);
                    onClose();
                  }}
                  className={cn(
                    "group flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs transition-colors cursor-pointer",
                    isActive ? "bg-[#24262b] text-[#ffffff]" : "text-[#c4c7cf] hover:bg-[#202227]",
                  )}
                >
                  <span
                    className="h-2 w-2 rounded-full shrink-0"
                    style={{ backgroundColor: item.color || "#1f5fbf" }}
                  />
                  <span className="flex-1 truncate font-medium">{item.label || item.name}</span>
                  {isActive && <Check className="h-3 w-3 text-[#79e0c0] shrink-0" />}
                  <div className="flex items-center gap-0.5 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity">
                    <button
                      type="button"
                      aria-label={`Update URL or re-pair ${item.label || item.name}`}
                      title="Update URL / Re-pair"
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenRepairModal(item);
                      }}
                      className="p-1 rounded text-[#9aa0aa] hover:text-[#e3e5ea] hover:bg-[#2e3036] cursor-pointer"
                    >
                      <Link2 className="h-3 w-3" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Remove ${item.label || item.name}`}
                      title="Forget realm from this browser"
                      onClick={(e) => {
                        e.stopPropagation();
                        onRemoveRealm(item.realmId);
                      }}
                      className="p-1 rounded text-[#9aa0aa] hover:text-[#f28b82] hover:bg-[#3b2022] cursor-pointer"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                </div>
              );
            })}

            {unpairedSuggestedLinks.map((link) => (
              <button
                key={link.name}
                type="button"
                onClick={() => {
                  onOpenPairModal(link.url);
                  onClose();
                }}
                className="w-full flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[#9aa0aa] hover:bg-[#202227] hover:text-[#e3e5ea] cursor-pointer text-left"
              >
                <Plus className="h-3 w-3 text-[#79e0c0] shrink-0" />
                <span className="truncate">Pair {link.name}</span>
              </button>
            ))}

            <button
              type="button"
              onClick={() => {
                onOpenPairModal();
                onClose();
              }}
              className="w-full flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[#79e0c0] hover:bg-[#202227] cursor-pointer text-left"
            >
              <Plus className="h-3.5 w-3.5 shrink-0" />
              <span>Pair another realm</span>
            </button>
          </div>
        )}
      </div>

      {/* New Chat Button */}
      <div className="p-3">
        <Button
          variant="primary"
          className="w-full justify-start"
          onClick={() => {
            onNewChat();
            onSelectTab("chat");
            onClose();
          }}
        >
          <Plus className="h-4 w-4" />
          <span>New chat</span>
        </Button>
      </div>

      {/* Primary Navigation */}
      <nav className="px-3 space-y-1">
        <button
          type="button"
          onClick={() => {
            onSelectTab("chat");
            onClose();
          }}
          className={cn(
            "w-full flex items-center justify-between rounded-xl px-3 py-2 text-xs font-medium transition-colors cursor-pointer",
            activeTab === "chat"
              ? "bg-[#24262b] text-[#ffffff]"
              : "text-[#9aa0aa] hover:bg-[#202227] hover:text-[#e3e5ea]",
          )}
        >
          <span className="flex items-center gap-2.5">
            <MessageSquare className="h-4 w-4" />
            <span>Conversation</span>
          </span>
        </button>

        <button
          type="button"
          onClick={() => {
            onSelectTab("memory");
            onClose();
          }}
          className={cn(
            "w-full flex items-center justify-between rounded-xl px-3 py-2 text-xs font-medium transition-colors cursor-pointer",
            activeTab === "memory"
              ? "bg-[#24262b] text-[#ffffff]"
              : "text-[#9aa0aa] hover:bg-[#202227] hover:text-[#e3e5ea]",
          )}
        >
          <span className="flex items-center gap-2.5">
            <Brain className="h-4 w-4" />
            <span>Memory &amp; Skills</span>
          </span>
          {pendingProposalsCount > 0 ? (
            <Badge tone="accent">{pendingProposalsCount}</Badge>
          ) : (
            <span className="text-[11px] text-[#727782]">{factsCount}</span>
          )}
        </button>

        <button
          type="button"
          onClick={() => {
            onSelectTab("reminders");
            onClose();
          }}
          className={cn(
            "w-full flex items-center justify-between rounded-xl px-3 py-2 text-xs font-medium transition-colors cursor-pointer",
            activeTab === "reminders"
              ? "bg-[#24262b] text-[#ffffff]"
              : "text-[#9aa0aa] hover:bg-[#202227] hover:text-[#e3e5ea]",
          )}
        >
          <span className="flex items-center gap-2.5">
            <Bell className={cn("h-4 w-4", dueRemindersCount > 0 && "text-[#fdd663]")} />
            <span>Reminders</span>
          </span>
          {dueRemindersCount > 0 ? (
            <Badge tone="warn">{dueRemindersCount}</Badge>
          ) : pendingRemindersCount > 0 ? (
            <span className="text-[11px] text-[#727782]">{pendingRemindersCount}</span>
          ) : null}
        </button>

        <button
          type="button"
          onClick={() => {
            onSelectTab("activity");
            onClose();
          }}
          className={cn(
            "w-full flex items-center justify-between rounded-xl px-3 py-2 text-xs font-medium transition-colors cursor-pointer",
            activeTab === "activity"
              ? "bg-[#24262b] text-[#ffffff]"
              : "text-[#9aa0aa] hover:bg-[#202227] hover:text-[#e3e5ea]",
          )}
        >
          <span className="flex items-center gap-2.5">
            {pendingApprovalsCount > 0 ? (
              <ShieldCheck className="h-4 w-4 text-[#fdd663]" />
            ) : (
              <Activity className="h-4 w-4" />
            )}
            <span>Approvals &amp; Tasks</span>
          </span>
          {pendingApprovalsCount > 0 && <Badge tone="warn">{pendingApprovalsCount}</Badge>}
        </button>

        <button
          type="button"
          onClick={() => {
            onSelectTab("devices");
            onClose();
          }}
          className={cn(
            "w-full flex items-center justify-between rounded-xl px-3 py-2 text-xs font-medium transition-colors cursor-pointer",
            activeTab === "devices"
              ? "bg-[#24262b] text-[#ffffff]"
              : "text-[#9aa0aa] hover:bg-[#202227] hover:text-[#e3e5ea]",
          )}
        >
          <span className="flex items-center gap-2.5">
            <Smartphone className="h-4 w-4" />
            <span>Paired Devices</span>
          </span>
          {activeDevicesCount > 0 && <span className="text-[11px] text-[#727782]">{activeDevicesCount}</span>}
        </button>
      </nav>

      {/* Saved Chat Sessions */}
      <div className="mt-4 px-4 pb-1.5 text-[10px] font-bold uppercase tracking-[0.14em] text-[#727782]">
        Chat history
      </div>
      <div className="flex-1 overflow-y-auto px-2.5 pb-3 space-y-1">
        {sessions.length === 0 && (
          <p className="px-2.5 py-2 text-xs text-[#727782]">Start a chat to save sessions here.</p>
        )}
        {sessions.map((s) => {
          const isActive = s.id === activeSessionId && activeTab === "chat";
          const isEditing = editingId === s.id;
          return (
            <div
              key={s.id}
              onClick={() => {
                if (!isEditing) {
                  onSelectSession(s.id);
                  onSelectTab("chat");
                  onClose();
                }
              }}
              className={cn(
                "group flex items-center gap-1.5 rounded-xl px-2.5 py-2 text-xs transition-colors cursor-pointer",
                isActive ? "bg-[#24262b] text-[#ffffff]" : "text-[#c4c7cf] hover:bg-[#202227]",
              )}
            >
              {isEditing ? (
                <form
                  className="flex flex-1 items-center gap-1"
                  onSubmit={(e) => {
                    e.preventDefault();
                    commitRename(s.id);
                  }}
                  onClick={(e) => e.stopPropagation()}
                >
                  <input
                    autoFocus
                    value={draftTitle}
                    onChange={(e) => setDraftTitle(e.target.value)}
                    onKeyDown={(e) => e.key === "Escape" && setEditingId(null)}
                    className="w-full rounded-lg border border-[#454954] bg-[#131314] px-2 py-1 text-xs text-[#e3e5ea] focus:outline-none"
                  />
                  <button
                    type="submit"
                    aria-label="Save title"
                    className="p-1 text-[#79e0c0] hover:bg-[#2e3036] rounded cursor-pointer"
                  >
                    <Check className="h-3.5 w-3.5" />
                  </button>
                </form>
              ) : (
                <>
                  <span className="flex-1 truncate">{s.title || "New chat"}</span>
                  <div className="flex items-center gap-0.5 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 transition-opacity">
                    <button
                      type="button"
                      aria-label="Rename chat"
                      onClick={(e) => startRename(s, e)}
                      className="p-1 rounded text-[#9aa0aa] hover:text-[#e3e5ea] hover:bg-[#2e3036] cursor-pointer"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>
                    <button
                      type="button"
                      aria-label="Delete chat"
                      onClick={(e) => {
                        e.stopPropagation();
                        onDeleteSession(s.id);
                      }}
                      className="p-1 rounded text-[#9aa0aa] hover:text-[#f28b82] hover:bg-[#3b2022] cursor-pointer"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                </>
              )}
            </div>
          );
        })}
      </div>

      {/* Footer status & lock */}
      <div className="border-t border-[#2b2d34] px-3 py-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs text-[#9aa0aa]">
          <span
            className={cn(
              "h-2 w-2 rounded-full",
              connected ? "bg-[#79e0c0]" : "bg-[#f28b82]",
            )}
          />
          <span>{connected ? "Connected" : "Offline"}</span>
        </div>
        <Button size="sm" variant="ghost" onClick={onLock}>
          <Lock className="h-3.5 w-3.5" />
          <span>Lock</span>
        </Button>
      </div>
    </aside>
  );

  return (
    <>
      {/* Desktop persistent sidebar */}
      <div className="hidden lg:block h-full shrink-0">{content}</div>

      {/* Mobile slide-over drawer */}
      {open && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="fixed inset-0 bg-black/60 backdrop-blur-xs" onClick={onClose} />
          <div className="relative z-10 h-full">{content}</div>
        </div>
      )}
    </>
  );
}
