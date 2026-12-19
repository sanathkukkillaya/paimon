import * as React from "react";
import { ArrowUp, Check, Copy, Sparkles, Square } from "lucide-react";
import { A2uiSurfaceRenderer } from "@/a2ui/SurfaceRenderer";
import { approvalToA2uiSurface, factProposalToA2uiSurface, skillProposalToA2uiSurface } from "@/a2ui/adapters";
import type { A2uiAction } from "@/a2ui/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { MarkdownMessage } from "@/components/MarkdownMessage";
import type { ApprovalItem, ChatMessage, FactProposal, PeerRealmStatus, SkillProposal, TaskItem } from "@/lib/types";

interface ChatViewProps {
  realmName: string;
  realmLabel: string;
  realmNotice: string;
  peerRealms: PeerRealmStatus[];
  coordinatorEnabled: boolean;
  targetRealm: string;
  onChangeTargetRealm: (realm: string) => void;
  messages: ChatMessage[];
  pendingOptimisticPrompt: string | null;
  activeTask: TaskItem | null;
  activeProgressText: string | null;
  approvals: ApprovalItem[];
  proposals: FactProposal[];
  skillProposals: SkillProposal[];
  busy: boolean;
  error: string;
  actionBusy: boolean;
  onSend: (prompt: string) => void;
  onCancelTask: (taskId: string) => void;
  onA2uiAction: (action: A2uiAction) => void;
  onClearSession: () => void;
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = React.useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // ignore if clipboard blocked
    }
  };
  return (
    <button
      type="button"
      onClick={copy}
      aria-label="Copy message"
      className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-[#9aa0aa] hover:bg-[#24262b] hover:text-[#e3e5ea] cursor-pointer"
    >
      {copied ? <Check className="h-3 w-3 text-[#79e0c0]" /> : <Copy className="h-3 w-3" />}
      <span>{copied ? "Copied" : "Copy"}</span>
    </button>
  );
}

export function ChatView({
  realmName,
  realmLabel,
  realmNotice,
  peerRealms,
  coordinatorEnabled,
  targetRealm,
  onChangeTargetRealm,
  messages,
  pendingOptimisticPrompt,
  activeTask,
  activeProgressText,
  approvals,
  proposals,
  skillProposals,
  busy,
  error,
  actionBusy,
  onSend,
  onCancelTask,
  onA2uiAction,
  onClearSession,
}: ChatViewProps) {
  const [prompt, setPrompt] = React.useState("");
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const textareaRef = React.useRef<HTMLTextAreaElement>(null);

  const visibleMessages = React.useMemo(() => {
    if (!pendingOptimisticPrompt) return messages;
    const last = messages[messages.length - 1];
    if (last && last.role === "user" && last.content === pendingOptimisticPrompt) {
      return messages;
    }
    return [...messages, { role: "user" as const, content: pendingOptimisticPrompt }];
  }, [messages, pendingOptimisticPrompt]);

  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [visibleMessages.length, approvals.length, proposals.length, skillProposals.length, activeTask?.state, activeProgressText]);

  const resizeTextarea = (el: HTMLTextAreaElement | null) => {
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  };

  const handleSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const trimmed = prompt.trim();
    if (!trimmed || busy) return;
    onSend(trimmed);
    setPrompt("");
    if (textareaRef.current) textareaRef.current.style.height = "auto";
  };

  const isRunning = Boolean(activeTask && activeTask.state === "running") || Boolean(pendingOptimisticPrompt);
  const selectedPeer = peerRealms.find((p) => p.name === targetRealm) || null;
  const showRouteBar = coordinatorEnabled && peerRealms.length > 0;

  return (
    <div className="flex flex-1 flex-col min-h-0">
      {/* Scrollable conversation stream */}
      <div ref={scrollRef} className="flex-1 overflow-y-auto px-3 sm:px-6 py-5">
        <div className="mx-auto max-w-3xl space-y-5">
          {visibleMessages.length === 0 && !isRunning && approvals.length === 0 && (
            <div className="py-16 text-center space-y-3">
              <div className="mx-auto h-12 w-12 rounded-2xl bg-gradient-to-br from-[#86edca] to-[#359c85] text-[#07221b] grid place-items-center shadow-lg">
                <Sparkles className="h-6 w-6" />
              </div>
              <h2 className="text-xl font-semibold text-[#e3e5ea]">Hello! Paimon is ready.</h2>
              <p className="text-sm text-[#9aa0aa] max-w-md mx-auto">
                Ask anything, run a daily briefing, search the web, or manage tasks inside the{" "}
                <span className="text-[#e3e5ea] font-medium">{realmLabel}</span> realm.
              </p>
              <div className="flex flex-wrap justify-center gap-2 pt-2">
                {["Give me my daily briefing", "What do you remember about me?"].map((sample) => (
                  <button
                    key={sample}
                    type="button"
                    onClick={() => onSend(sample)}
                    disabled={busy}
                    className="rounded-full border border-[#353841] bg-[#1b1c1f] px-3.5 py-1.5 text-xs text-[#c4c7cf] hover:bg-[#24262b] hover:text-[#e3e5ea] cursor-pointer"
                  >
                    {sample}
                  </button>
                ))}
              </div>
            </div>
          )}

          {visibleMessages.map((msg, idx) => {
            const isUser = msg.role === "user";
            if (isUser) {
              return (
                <div key={`${idx}-${msg.content.slice(0, 16)}`} className="flex justify-end">
                  <div className="max-w-[85%] sm:max-w-[75%] rounded-2xl rounded-br-sm bg-[#243947] border border-[#335266] px-4 py-2.5 text-sm text-[#edf3f7] whitespace-pre-wrap break-words shadow-sm">
                    {msg.content}
                  </div>
                </div>
              );
            }
            return (
              <div key={`${idx}-${msg.content.slice(0, 16)}`} className="flex items-start gap-3">
                <div className="mt-0.5 h-7 w-7 shrink-0 rounded-xl bg-gradient-to-br from-[#86edca] to-[#359c85] text-[#07221b] text-xs font-black grid place-items-center">
                  P
                </div>
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="rounded-2xl rounded-tl-sm bg-[#1b1c1f] border border-[#2c2f37] px-4 py-3 shadow-sm">
                    <MarkdownMessage content={msg.content} />
                  </div>
                  <div className="flex items-center gap-2 pl-1">
                    <CopyButton text={msg.content} />
                  </div>
                </div>
              </div>
            );
          })}

          {/* Live thinking / tool-progress bubble */}
          {isRunning && (
            <div className="flex items-start gap-3">
              <div className="mt-0.5 h-7 w-7 shrink-0 rounded-xl bg-gradient-to-br from-[#86edca] to-[#359c85] text-[#07221b] text-xs font-black grid place-items-center">
                P
              </div>
              <div className="rounded-2xl rounded-tl-sm bg-[#1b1c1f] border border-[#2c6656]/70 px-4 py-3 flex items-center gap-3">
                <div className="flex items-center gap-1" aria-hidden="true">
                  <span className="h-1.5 w-1.5 rounded-full bg-[#79e0c0] paimon-dot-1" />
                  <span className="h-1.5 w-1.5 rounded-full bg-[#79e0c0] paimon-dot-2" />
                  <span className="h-1.5 w-1.5 rounded-full bg-[#79e0c0] paimon-dot-3" />
                </div>
                <span className="text-xs font-medium text-[#a8e6cf]">
                  {activeProgressText || "Paimon is thinking…"}
                </span>
              </div>
            </div>
          )}

          {/* Inline A2UI Pending Tool Approvals */}
          {approvals.length > 0 && (
            <div className="space-y-3 pt-1">
              {approvals.map((item) => (
                <div key={item.approval_id} className="sm:pl-10">
                  <A2uiSurfaceRenderer
                    surface={approvalToA2uiSurface(item)}
                    busy={actionBusy}
                    onAction={onA2uiAction}
                  />
                </div>
              ))}
            </div>
          )}

          {/* Inline A2UI Pending Fact Proposals */}
          {proposals.length > 0 && (
            <div className="space-y-3 pt-1">
              {proposals.map((item) => (
                <div key={item.id} className="sm:pl-10">
                  <A2uiSurfaceRenderer
                    surface={factProposalToA2uiSurface(item)}
                    busy={actionBusy}
                    onAction={onA2uiAction}
                  />
                </div>
              ))}
            </div>
          )}

          {/* Inline A2UI Pending Skill Proposals */}
          {skillProposals.length > 0 && (
            <div className="space-y-3 pt-1">
              {skillProposals.map((item) => (
                <div key={item.id} className="sm:pl-10">
                  <A2uiSurfaceRenderer
                    surface={skillProposalToA2uiSurface(item)}
                    busy={actionBusy}
                    onAction={onA2uiAction}
                  />
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Sticky Bottom Composer */}
      <div className="border-t border-[#2b2d34] bg-[#131314]/95 backdrop-blur-sm px-3 sm:px-6 py-3">
        <div className="mx-auto max-w-3xl space-y-2">
          {showRouteBar && (
            <div className="flex flex-wrap items-center justify-between gap-2 px-1">
              <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Target execution realm">
                <span className="text-[11px] text-[#9aa0aa] mr-1">Run in:</span>
                <button
                  type="button"
                  onClick={() => onChangeTargetRealm(realmName)}
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium cursor-pointer transition-colors ${
                    targetRealm === realmName
                      ? "border-[#79e0c0] bg-[#19332c] text-[#a8e6cf]"
                      : "border-[#353841] bg-[#1b1c1f] text-[#9aa0aa] hover:text-[#e3e5ea]"
                  }`}
                >
                  {realmLabel} (local)
                </button>
                {peerRealms.map((peer) => {
                  const selected = targetRealm === peer.name;
                  return (
                    <button
                      key={peer.name}
                      type="button"
                      disabled={!peer.has_token}
                      title={
                        peer.has_token
                          ? `Delegate prompt to ${peer.label} (${peer.url})`
                          : `${peer.label} requires a peer token before delegation`
                      }
                      onClick={() => onChangeTargetRealm(peer.name)}
                      className={`rounded-full border px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                        !peer.has_token
                          ? "border-[#2c2f37] bg-[#17181b] text-[#5e6470] cursor-not-allowed"
                          : selected
                            ? "border-[#e68a73] bg-[#361d19] text-[#ffd4c9] cursor-pointer"
                            : "border-[#353841] bg-[#1b1c1f] text-[#c4c7cf] hover:text-[#ffffff] cursor-pointer"
                      }`}
                    >
                      {peer.label}
                      {!peer.has_token ? " (no token)" : ""}
                    </button>
                  );
                })}
              </div>
              {selectedPeer && (
                <span className="text-[11px] text-[#fde7a3]">
                  Runs in {selectedPeer.label} · import requires approval
                </span>
              )}
            </div>
          )}
          {realmNotice && (
            <div className="rounded-xl border border-[#6e5c2b] bg-[#2a2414] px-3 py-1.5 text-[11px] text-[#fde7a3]">
              {realmNotice}
            </div>
          )}
          {error && (
            <p role="alert" className="text-xs text-[#f28b82] px-1">
              {error}
            </p>
          )}
          <form
            onSubmit={handleSubmit}
            className="flex items-end gap-2 rounded-2xl border border-[#353841] bg-[#1b1c1f] p-2 focus-within:border-[#79e0c0]/70 transition-colors"
          >
            <textarea
              ref={textareaRef}
              rows={1}
              maxLength={12000}
              value={prompt}
              onChange={(e) => {
                setPrompt(e.target.value);
                resizeTextarea(e.target);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSubmit();
                }
              }}
              placeholder={
                selectedPeer
                  ? `Ask ${selectedPeer.label} via ${realmLabel}…`
                  : `Message Paimon (${realmLabel})…`
              }
              aria-label="Message"
              className="flex-1 resize-none bg-transparent px-2.5 py-2 text-sm text-[#e3e5ea] placeholder:text-[#727782] focus:outline-none max-h-[180px]"
            />
            {activeTask && activeTask.state === "running" ? (
              <Button
                type="button"
                variant="danger"
                size="icon"
                aria-label="Stop running task"
                onClick={() => onCancelTask(activeTask.task_id)}
              >
                <Square className="h-4 w-4 fill-current" />
              </Button>
            ) : (
              <Button
                type="submit"
                variant="primary"
                size="icon"
                disabled={busy || !prompt.trim()}
                aria-label="Send message"
              >
                <ArrowUp className="h-4 w-4" />
              </Button>
            )}
          </form>
          <div className="flex items-center justify-between px-1 text-[11px] text-[#727782]">
            <span>Sensitive tools pause for your approval · Enter to send, Shift+Enter for newline</span>
            {visibleMessages.length > 0 && (
              <button
                type="button"
                onClick={onClearSession}
                className="text-[#9aa0aa] hover:text-[#e3e5ea] cursor-pointer"
              >
                Clear chat
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function PendingStatusPill({
  approvalsCount,
  proposalsCount,
  onClick,
}: {
  approvalsCount: number;
  proposalsCount: number;
  onClick: () => void;
}) {
  const total = approvalsCount + proposalsCount;
  if (total === 0) return null;
  return (
    <button type="button" onClick={onClick} className="cursor-pointer">
      <Badge tone={approvalsCount > 0 ? "warn" : "accent"}>
        {total} pending
      </Badge>
    </button>
  );
}
