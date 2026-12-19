import * as React from "react";
import { Check, Copy, KeyRound, Plus, RefreshCw, ShieldOff, Smartphone } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { formatTime } from "@/lib/api";
import type { DeviceTokenInfo } from "@/lib/types";

interface DevicesViewProps {
  tokens: DeviceTokenInfo[];
  authKind: string;
  currentTokenId: string | null;
  loading: boolean;
  busy: boolean;
  error: string;
  issuedToken: { token: string; device: DeviceTokenInfo } | null;
  onDismissIssuedToken: () => void;
  onIssueToken: (label: string, expiryDays: number | null) => Promise<void>;
  onRevokeToken: (tokenId: string) => Promise<void>;
  onRefresh: () => void;
}

const EXPIRY_OPTIONS: Array<{ label: string; days: number | null }> = [
  { label: "No expiry", days: null },
  { label: "7 days", days: 7 },
  { label: "30 days", days: 30 },
  { label: "90 days", days: 90 },
];

export function DevicesView({
  tokens,
  authKind,
  currentTokenId,
  loading,
  busy,
  error,
  issuedToken,
  onDismissIssuedToken,
  onIssueToken,
  onRevokeToken,
  onRefresh,
}: DevicesViewProps) {
  const [label, setLabel] = React.useState("");
  const [expiryDays, setExpiryDays] = React.useState<number | null>(30);
  const [copied, setCopied] = React.useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = label.trim();
    if (!trimmed || busy) return;
    await onIssueToken(trimmed, expiryDays);
    setLabel("");
    setCopied(false);
  };

  const handleCopy = async (value: string) => {
    try {
      await navigator.clipboard?.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const sortedTokens = React.useMemo(() => {
    return [...tokens].sort((a, b) => {
      if (a.active !== b.active) return a.active ? -1 : 1;
      return b.created_at.localeCompare(a.created_at);
    });
  }, [tokens]);

  return (
    <div className="flex-1 overflow-y-auto px-3 sm:px-6 py-6">
      <div className="mx-auto max-w-3xl space-y-6">
        <section className="space-y-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                Per-Device Authentication
              </p>
              <h2 className="text-lg font-semibold text-[#e3e5ea]">Paired Devices</h2>
            </div>
            <Badge tone={authKind === "bootstrap" ? "neutral" : "accent"}>
              {authKind === "bootstrap" ? "Bootstrap admin session" : "Device token session"}
            </Badge>
          </div>

          <Card className="p-4 sm:p-5 space-y-4">
            <div className="flex items-start gap-3">
              <div className="h-9 w-9 rounded-xl bg-[#24262b] border border-[#353841] grid place-items-center text-[#79e0c0] shrink-0">
                <KeyRound className="h-4 w-4" />
              </div>
              <div className="space-y-1">
                <h3 className="text-sm font-semibold text-[#e3e5ea]">Pair a new device</h3>
                <p className="text-xs text-[#9aa0aa]">
                  Issue an independent revocable token for a phone or browser. Only a salted hash is stored on this host.
                </p>
              </div>
            </div>

            <form onSubmit={handleSubmit} className="flex flex-col sm:flex-row gap-2.5">
              <Input
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="Device label (e.g. Pixel 9, Work iPad)"
                maxLength={80}
                disabled={busy}
                className="flex-1"
              />
              <select
                aria-label="Token expiry"
                value={expiryDays === null ? "none" : String(expiryDays)}
                onChange={(e) => setExpiryDays(e.target.value === "none" ? null : Number(e.target.value))}
                disabled={busy}
                className="h-10 rounded-xl border border-[#353841] bg-[#131314] px-3 text-xs text-[#e3e5ea] focus:outline-none focus:ring-2 focus:ring-[#79e0c0]/40"
              >
                {EXPIRY_OPTIONS.map((opt) => (
                  <option key={opt.label} value={opt.days === null ? "none" : String(opt.days)}>
                    {opt.label}
                  </option>
                ))}
              </select>
              <Button type="submit" variant="primary" disabled={!label.trim() || busy}>
                <Plus className="h-4 w-4" />
                <span>Issue token</span>
              </Button>
            </form>

            {error && (
              <p role="alert" className="text-xs text-[#f28b82]">
                {error}
              </p>
            )}
          </Card>

          {issuedToken && (
            <Card className="p-4 sm:p-5 space-y-3 border-[#2b6b59] bg-[#162722]">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-[10px] font-extrabold uppercase tracking-[0.16em] text-[#79e0c0]">
                    Save Token Now
                  </p>
                  <h3 className="text-sm font-semibold text-[#e3e5ea]">
                    Token issued for {issuedToken.device.label}
                  </h3>
                </div>
                <Button size="sm" variant="ghost" onClick={onDismissIssuedToken}>
                  Dismiss
                </Button>
              </div>
              <p className="text-xs text-[#b7e4d6]">
                Copy this secret into your phone browser now. It cannot be retrieved again after you dismiss this notice.
              </p>
              <div className="flex items-center gap-2">
                <code className="flex-1 rounded-xl border border-[#2b6b59] bg-[#101815] px-3 py-2 text-xs font-mono text-[#e3f7ef] break-all select-all">
                  {issuedToken.token}
                </code>
                <Button size="sm" variant="secondary" onClick={() => handleCopy(issuedToken.token)}>
                  {copied ? <Check className="h-3.5 w-3.5 text-[#79e0c0]" /> : <Copy className="h-3.5 w-3.5" />}
                  <span>{copied ? "Copied" : "Copy"}</span>
                </Button>
              </div>
            </Card>
          )}
        </section>

        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-semibold text-[#e3e5ea]">Device Tokens</h3>
              <Badge>{tokens.filter((item) => item.active).length} active</Badge>
            </div>
            <Button size="sm" variant="outline" onClick={onRefresh} disabled={loading || busy}>
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Refresh</span>
            </Button>
          </div>

          {loading && tokens.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa]">Loading device tokens…</Card>
          ) : sortedTokens.length === 0 ? (
            <Card className="p-5 text-sm text-[#9aa0aa] flex items-center gap-2.5">
              <Smartphone className="h-4 w-4 shrink-0" />
              <span>
                No per-device tokens issued yet. Issue one above to connect a phone without sharing PAIMON_API_TOKEN.
              </span>
            </Card>
          ) : (
            <div className="space-y-2.5">
              {sortedTokens.map((device) => {
                const isCurrent = currentTokenId !== null && device.id === currentTokenId;
                const statusTone = device.active
                  ? ("accent" as const)
                  : device.revoked
                    ? ("danger" as const)
                    : ("warn" as const);
                const statusLabel = device.active ? "Active" : device.revoked ? "Revoked" : "Expired";
                return (
                  <Card key={device.id} className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                    <div className="space-y-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium text-[#e3e5ea] break-words">
                          {device.label}
                        </span>
                        <Badge tone={statusTone}>{statusLabel}</Badge>
                        {isCurrent && <Badge tone="neutral">This device</Badge>}
                      </div>
                      <p className="text-xs text-[#9aa0aa] break-words">
                        ID <span className="font-mono text-[#c4c7cf]">{device.id}</span> · Created{" "}
                        {formatTime(device.created_at)}
                      </p>
                      <p className="text-xs text-[#727782] break-words">
                        Last used: {device.last_used_at ? formatTime(device.last_used_at) : "never"} · Expires:{" "}
                        {device.expires_at ? formatTime(device.expires_at) : "never"}
                        {device.revoked_at ? ` · Revoked: ${formatTime(device.revoked_at)}` : ""}
                      </p>
                    </div>
                    {!device.revoked && (
                      <Button
                        size="sm"
                        variant="danger"
                        disabled={busy}
                        onClick={() => onRevokeToken(device.id)}
                        className="shrink-0 self-start sm:self-center"
                      >
                        <ShieldOff className="h-3.5 w-3.5" />
                        <span>{isCurrent ? "Revoke & Lock" : "Revoke"}</span>
                      </Button>
                    )}
                  </Card>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
