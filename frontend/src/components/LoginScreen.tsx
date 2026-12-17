import * as React from "react";
import { LockKeyhole, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

interface LoginScreenProps {
  initialRemember: boolean;
  error: string;
  connecting: boolean;
  onConnect: (token: string, remember: boolean) => void;
}

export function LoginScreen({ initialRemember, error, connecting, onConnect }: LoginScreenProps) {
  const [token, setToken] = React.useState("");
  const [remember, setRemember] = React.useState(initialRemember);
  const isFileProtocol = typeof window !== "undefined" && window.location.protocol === "file:";

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!token.trim() || connecting) return;
    onConnect(token.trim(), remember);
    setToken("");
  };

  return (
    <div className="min-h-full flex items-center justify-center p-4 bg-[#131314]">
      <Card className="w-full max-w-md p-6 sm:p-8 space-y-5 bg-[#1b1c1f] border-[#353841] shadow-2xl">
        <div className="flex items-center gap-3">
          <div className="h-11 w-11 rounded-2xl bg-gradient-to-br from-[#86edca] to-[#359c85] text-[#07221b] font-black text-xl grid place-items-center shadow-lg">
            P
          </div>
          <div>
            <p className="text-[10px] font-extrabold tracking-[0.18em] text-[#79e0c0] uppercase">
              Private Realm
            </p>
            <h1 className="text-xl font-semibold text-[#e3e5ea]">Connect to Paimon</h1>
          </div>
        </div>

        <p className="text-sm text-[#9aa0aa] leading-relaxed">
          Enter this realm’s access token. By default it stays only in this browser tab and clears when closed.
        </p>

        {isFileProtocol && (
          <div className="rounded-xl border border-[#6e5c2b] bg-[#382f18] p-3 text-xs text-[#fde7a3] flex gap-2.5">
            <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
            <div>
              Open Paimon through its local server instead of a file URL:{" "}
              <code className="font-mono">.\venv\Scripts\python.exe .\pwa_server.py --realm personal</code>
            </div>
          </div>
        )}

        <form onSubmit={submit} className="space-y-4">
          <div className="space-y-1.5">
            <label htmlFor="token" className="block text-xs font-medium text-[#9aa0aa]">
              Access token
            </label>
            <Input
              id="token"
              type="password"
              autoComplete="current-password"
              placeholder="Paste realm bearer token…"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              required
              disabled={isFileProtocol || connecting}
            />
          </div>

          <label className="flex items-center gap-2.5 text-xs text-[#c4c7cf] cursor-pointer select-none">
            <input
              type="checkbox"
              checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
              className="h-4 w-4 rounded accent-[#79e0c0]"
            />
            <span>Remember this device (14 days)</span>
          </label>

          <Button type="submit" variant="primary" className="w-full" disabled={isFileProtocol || connecting}>
            <LockKeyhole className="h-4 w-4" />
            <span>{connecting ? "Connecting…" : "Connect"}</span>
          </Button>
        </form>

        {error && (
          <p role="alert" className="text-xs text-[#f28b82] leading-relaxed">
            {error}
          </p>
        )}
      </Card>
    </div>
  );
}
