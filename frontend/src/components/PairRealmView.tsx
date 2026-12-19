import * as React from "react";
import {
  Camera,
  CheckCircle2,
  ClipboardPaste,
  Globe,
  KeyRound,
  Link2,
  ShieldAlert,
  Upload,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { normalizeRealmUrl, publicApiRequest } from "@/lib/api";
import type { PublicRealmInfo, StoredRealmProfile } from "@/lib/types";
import { cn } from "@/lib/utils";

type PairTab = "url" | "paste" | "qr";
type CredentialMode = "pair" | "token";

export interface PairSubmitPayload {
  url: string;
  label: string;
  credential: string;
  mode: CredentialMode;
  existingRealm?: StoredRealmProfile | null;
}

interface PairRealmViewProps {
  modal?: boolean;
  editingRealm?: StoredRealmProfile | null;
  suggestedUrl?: string;
  initialError?: string;
  busy: boolean;
  onClose?: () => void;
  onSubmitPair: (payload: PairSubmitPayload) => Promise<void>;
  onTryReuseToken?: (realm: StoredRealmProfile, newUrl: string) => Promise<boolean>;
}

interface ParsedBundle {
  url: string;
  code?: string;
  token?: string;
  label?: string;
}

function parsePairingBundle(rawText: string): ParsedBundle | null {
  const text = String(rawText || "").trim();
  if (!text) return null;

  if (text.startsWith("{")) {
    try {
      const obj = JSON.parse(text) as Record<string, unknown>;
      const url = normalizeRealmUrl(String(obj.url || obj.realm_url || ""));
      const code = typeof obj.code === "string" ? obj.code.trim() : typeof obj.pairing_code === "string" ? obj.pairing_code.trim() : "";
      const token = typeof obj.token === "string" ? obj.token.trim() : typeof obj.bootstrap_token === "string" ? obj.bootstrap_token.trim() : "";
      const label = typeof obj.label === "string" ? obj.label.trim() : "";
      if (!url) return null;
      return { url, code: code || undefined, token: token || undefined, label: label || undefined };
    } catch {
      return null;
    }
  }

  if (text.toLowerCase().startsWith("paimon://")) {
    try {
      const parsed = new URL(text);
      const url = normalizeRealmUrl(parsed.searchParams.get("url") || "");
      const code = (parsed.searchParams.get("code") || "").trim();
      const token = (parsed.searchParams.get("token") || "").trim();
      const label = (parsed.searchParams.get("label") || "").trim();
      if (!url) return null;
      return { url, code: code || undefined, token: token || undefined, label: label || undefined };
    } catch {
      return null;
    }
  }

  const directUrl = normalizeRealmUrl(text);
  if (directUrl) {
    return { url: directUrl };
  }
  return null;
}

function defaultDeviceLabel(): string {
  if (typeof navigator === "undefined") return "Web Browser";
  const ua = navigator.userAgent || "";
  if (/android/i.test(ua)) return "Android Browser";
  if (/iphone|ipad|ipod/i.test(ua)) return "iPhone / iPad";
  if (/windows/i.test(ua)) return "Windows Browser";
  if (/macintosh/i.test(ua)) return "Mac Browser";
  return "Web Browser";
}

interface BarcodeDetectorLike {
  detect(source: ImageBitmapSource): Promise<Array<{ rawValue?: string }>>;
}

declare global {
  interface Window {
    BarcodeDetector?: new (options?: { formats?: string[] }) => BarcodeDetectorLike;
  }
}

export function PairRealmView({
  modal = false,
  editingRealm = null,
  suggestedUrl = "",
  initialError = "",
  busy,
  onClose,
  onSubmitPair,
  onTryReuseToken,
}: PairRealmViewProps) {
  const isRepair = Boolean(editingRealm);
  const [tab, setTab] = React.useState<PairTab>("url");
  const [urlInput, setUrlInput] = React.useState(() => editingRealm?.url || suggestedUrl || "");
  const [deviceLabel, setDeviceLabel] = React.useState(() => defaultDeviceLabel());
  const [credentialMode, setCredentialMode] = React.useState<CredentialMode>("pair");
  const [credential, setCredential] = React.useState("");
  const [bundleText, setBundleText] = React.useState("");

  const [probeInfo, setProbeInfo] = React.useState<PublicRealmInfo | null>(null);
  const [probing, setProbing] = React.useState(false);
  const [localError, setLocalError] = React.useState(initialError);

  const [cameraActive, setCameraActive] = React.useState(false);
  const videoRef = React.useRef<HTMLVideoElement | null>(null);
  const streamRef = React.useRef<MediaStream | null>(null);

  const isFileProtocol = typeof window !== "undefined" && window.location.protocol === "file:";
  const barcodeSupported = typeof window !== "undefined" && typeof window.BarcodeDetector === "function";

  React.useEffect(() => {
    setLocalError(initialError);
  }, [initialError]);

  React.useEffect(() => {
    if (editingRealm) {
      setUrlInput(editingRealm.url || suggestedUrl || "");
    } else if (!urlInput && suggestedUrl) {
      setUrlInput(suggestedUrl);
    }
  }, [editingRealm, suggestedUrl]);

  const stopCamera = React.useCallback(() => {
    if (streamRef.current) {
      for (const track of streamRef.current.getTracks()) {
        track.stop();
      }
      streamRef.current = null;
    }
    setCameraActive(false);
  }, []);

  React.useEffect(() => {
    return () => stopCamera();
  }, [stopCamera]);

  const handleProbe = async (candidateUrl?: string) => {
    const cleanUrl = normalizeRealmUrl(candidateUrl ?? urlInput);
    if (!cleanUrl) {
      setLocalError("Enter a valid https:// (or loopback http://) realm URL.");
      return null;
    }
    setProbing(true);
    setLocalError("");
    try {
      const info = await publicApiRequest<PublicRealmInfo>(cleanUrl, "/info");
      setProbeInfo(info);
      return info;
    } catch (err) {
      setProbeInfo(null);
      setLocalError(
        err instanceof Error
          ? `${err.message}. Verify the URL is reachable and lists this shell origin in PAIMON_ALLOWED_ORIGINS.`
          : "Could not reach realm /api/info",
      );
      return null;
    } finally {
      setProbing(false);
    }
  };

  const applyParsedBundle = async (parsed: ParsedBundle) => {
    stopCamera();
    setUrlInput(parsed.url);
    if (parsed.label) setDeviceLabel(parsed.label);
    if (parsed.token) {
      setCredentialMode("token");
      setCredential(parsed.token);
      await onSubmitPair({
        url: parsed.url,
        label: parsed.label || deviceLabel.trim() || "Paired browser",
        credential: parsed.token,
        mode: "token",
        existingRealm: editingRealm,
      });
      return;
    }
    if (parsed.code) {
      setCredentialMode("pair");
      setCredential(parsed.code);
      await onSubmitPair({
        url: parsed.url,
        label: parsed.label || deviceLabel.trim() || "Paired browser",
        credential: parsed.code,
        mode: "pair",
        existingRealm: editingRealm,
      });
      return;
    }
    setTab("url");
    await handleProbe(parsed.url);
  };

  const handleUrlSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || isFileProtocol) return;
    const cleanUrl = normalizeRealmUrl(urlInput);
    if (!cleanUrl) {
      setLocalError("Enter a valid https:// (or loopback http://) realm URL.");
      return;
    }
    setLocalError("");

    // When updating a tunnel URL on an already-paired realm and no new credential was typed,
    // try reusing the existing stored device token first.
    if (editingRealm && editingRealm.token && !credential.trim() && onTryReuseToken) {
      const ok = await onTryReuseToken(editingRealm, cleanUrl);
      if (ok) return;
      setLocalError("Saved token did not authenticate on the new URL. Enter a pairing code or password below.");
      return;
    }

    if (!credential.trim()) {
      setLocalError(
        credentialMode === "token"
          ? "Enter a device token or bootstrap token."
          : "Enter a one-time pairing code (pair_...) or realm password.",
      );
      return;
    }

    try {
      await onSubmitPair({
        url: cleanUrl,
        label: deviceLabel.trim() || "Paired browser",
        credential: credential.trim(),
        mode: credentialMode,
        existingRealm: editingRealm,
      });
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Pairing failed");
    }
  };

  const handlePasteSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || isFileProtocol) return;
    const parsed = parsePairingBundle(bundleText);
    if (!parsed) {
      setLocalError('Paste a valid JSON bundle ({"url":"https://...","code":"pair_..."}) or paimon://pair?... link.');
      return;
    }
    setLocalError("");
    try {
      await applyParsedBundle(parsed);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Pairing failed");
    }
  };

  const startCameraScan = async () => {
    if (!barcodeSupported || !navigator.mediaDevices?.getUserMedia) {
      setLocalError("Camera QR scanning is not supported in this browser. Use Paste Bundle or URL instead.");
      return;
    }
    setLocalError("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: "environment" } },
        audio: false,
      });
      streamRef.current = stream;
      setCameraActive(true);
      const video = videoRef.current;
      if (video) {
        video.srcObject = stream;
        await video.play();
      }
      const detector = new window.BarcodeDetector!({ formats: ["qr_code"] });
      const scanFrame = async () => {
        if (!streamRef.current || !videoRef.current) return;
        try {
          if (videoRef.current.readyState >= 2) {
            const codes = await detector.detect(videoRef.current);
            for (const code of codes) {
              const parsed = parsePairingBundle(code.rawValue || "");
              if (parsed) {
                await applyParsedBundle(parsed);
                return;
              }
            }
          }
        } catch {
          // ignore transient frame decode error
        }
        if (streamRef.current) {
          window.requestAnimationFrame(() => {
            void scanFrame();
          });
        }
      };
      window.requestAnimationFrame(() => {
        void scanFrame();
      });
    } catch (err) {
      stopCamera();
      setLocalError(err instanceof Error ? err.message : "Could not access camera.");
    }
  };

  const handleQrImageUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (!barcodeSupported) {
      setLocalError("QR image decoding is not supported in this browser. Paste the JSON bundle instead.");
      return;
    }
    try {
      const bitmap = await createImageBitmap(file);
      const detector = new window.BarcodeDetector!({ formats: ["qr_code"] });
      const results = await detector.detect(bitmap);
      for (const item of results) {
        const parsed = parsePairingBundle(item.rawValue || "");
        if (parsed) {
          await applyParsedBundle(parsed);
          return;
        }
      }
      setLocalError("No valid Paimon pairing QR code was found in that image.");
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : "Failed to read QR image.");
    } finally {
      e.target.value = "";
    }
  };

  const card = (
    <Card className="w-full max-w-lg p-5 sm:p-7 space-y-5 bg-[#1b1c1f] border-[#353841] shadow-2xl">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="h-10 w-10 rounded-2xl bg-gradient-to-br from-[#86edca] to-[#359c85] text-[#07221b] font-black text-lg grid place-items-center shadow-lg shrink-0">
            P
          </div>
          <div>
            <p className="text-[10px] font-extrabold tracking-[0.18em] text-[#79e0c0] uppercase">
              {isRepair ? "Update Realm URL / Re-pair" : "Multi-Realm Shell"}
            </p>
            <h1 className="text-lg sm:text-xl font-semibold text-[#e3e5ea]">
              {isRepair ? `Reconnect ${editingRealm?.label || editingRealm?.name}` : "Pair a Paimon Realm"}
            </h1>
          </div>
        </div>
        {modal && onClose && (
          <button
            type="button"
            onClick={() => {
              stopCamera();
              onClose();
            }}
            aria-label="Close pairing dialog"
            className="rounded-lg p-1.5 text-[#9aa0aa] hover:bg-[#24262b] hover:text-[#e3e5ea] cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        )}
      </div>

      <p className="text-xs sm:text-sm text-[#9aa0aa] leading-relaxed">
        {isRepair
          ? "Paste the updated tunnel or host URL. If your device token is still valid on the server, Paimon reconnects without issuing a new token."
          : "Pair one or more Paimon realms (Personal, Office) into this browser. Tokens are stored per-realm in IndexedDB and can be revoked per device."}
      </p>

      {isFileProtocol && (
        <div className="rounded-xl border border-[#6e5c2b] bg-[#382f18] p-3 text-xs text-[#fde7a3] flex gap-2.5">
          <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" />
          <div>
            Open Paimon through a local or HTTPS server instead of a file URL:{" "}
            <code className="font-mono">.\venv\Scripts\python.exe .\pwa_server.py --realm personal</code>
          </div>
        </div>
      )}

      {/* Tabs */}
      <div className="grid grid-cols-3 gap-1.5 rounded-xl bg-[#131314] p-1 border border-[#2b2d34]">
        <button
          type="button"
          onClick={() => {
            stopCamera();
            setTab("url");
          }}
          className={cn(
            "flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-medium transition-colors cursor-pointer",
            tab === "url" ? "bg-[#24262b] text-[#ffffff]" : "text-[#9aa0aa] hover:text-[#e3e5ea]",
          )}
        >
          <Globe className="h-3.5 w-3.5" />
          <span>URL</span>
        </button>
        <button
          type="button"
          onClick={() => {
            stopCamera();
            setTab("paste");
          }}
          className={cn(
            "flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-medium transition-colors cursor-pointer",
            tab === "paste" ? "bg-[#24262b] text-[#ffffff]" : "text-[#9aa0aa] hover:text-[#e3e5ea]",
          )}
        >
          <ClipboardPaste className="h-3.5 w-3.5" />
          <span>Paste Bundle</span>
        </button>
        <button
          type="button"
          onClick={() => setTab("qr")}
          className={cn(
            "flex items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-medium transition-colors cursor-pointer",
            tab === "qr" ? "bg-[#24262b] text-[#ffffff]" : "text-[#9aa0aa] hover:text-[#e3e5ea]",
          )}
        >
          <Camera className="h-3.5 w-3.5" />
          <span>Scan QR</span>
        </button>
      </div>

      {tab === "url" && (
        <form onSubmit={handleUrlSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <label htmlFor="realm-url" className="block text-xs font-medium text-[#9aa0aa]">
              Realm URL
            </label>
            <div className="flex gap-2">
              <Input
                id="realm-url"
                type="url"
                placeholder="https://paimon-personal.example.com"
                value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                required
                disabled={isFileProtocol || busy}
                className="flex-1"
              />
              <Button
                type="button"
                variant="outline"
                onClick={() => void handleProbe()}
                disabled={isFileProtocol || busy || probing || !urlInput.trim()}
              >
                {probing ? "Checking…" : "Check"}
              </Button>
            </div>
          </div>

          {probeInfo && (
            <div className="rounded-xl border border-[#2b6b59] bg-[#162722] p-3 text-xs space-y-1">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-medium text-[#e3f7ef]">
                  <CheckCircle2 className="h-3.5 w-3.5 text-[#79e0c0]" />
                  <span>{probeInfo.label || probeInfo.realm}</span>
                </span>
                <Badge tone="accent">{probeInfo.realm}</Badge>
              </div>
              {probeInfo.notice && <p className="text-[#b7e4d6]">{probeInfo.notice}</p>}
            </div>
          )}

          <div className="space-y-1.5">
            <label htmlFor="device-label" className="block text-xs font-medium text-[#9aa0aa]">
              This device label
            </label>
            <Input
              id="device-label"
              type="text"
              placeholder="Pixel 9, Laptop Chrome…"
              maxLength={80}
              value={deviceLabel}
              onChange={(e) => setDeviceLabel(e.target.value)}
              disabled={isFileProtocol || busy}
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <label htmlFor="pair-credential" className="block text-xs font-medium text-[#9aa0aa]">
                {credentialMode === "pair"
                  ? isRepair
                    ? "Pairing code or password (optional if token still valid)"
                    : "Pairing code (pair_...) or realm password"
                  : "Existing device token (pmn_...)"}
              </label>
              <button
                type="button"
                onClick={() => setCredentialMode((m) => (m === "pair" ? "token" : "pair"))}
                className="text-[11px] text-[#79e0c0] hover:underline cursor-pointer"
              >
                {credentialMode === "pair" ? "Use existing device token" : "Use pairing code / password"}
              </button>
            </div>
            <Input
              id="pair-credential"
              type="password"
              autoComplete="current-password"
              placeholder={
                credentialMode === "pair"
                  ? "pair_... or realm PAIMON_API_TOKEN"
                  : "pmn_..."
              }
              value={credential}
              onChange={(e) => setCredential(e.target.value)}
              disabled={isFileProtocol || busy}
            />
          </div>

          <Button type="submit" variant="primary" className="w-full" disabled={isFileProtocol || busy}>
            <KeyRound className="h-4 w-4" />
            <span>
              {busy
                ? "Connecting…"
                : isRepair && editingRealm?.token && !credential.trim()
                  ? "Reconnect with saved token"
                  : isRepair
                    ? "Re-pair Realm"
                    : "Pair & Connect"}
            </span>
          </Button>
        </form>
      )}

      {tab === "paste" && (
        <form onSubmit={handlePasteSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <label htmlFor="pairing-bundle" className="block text-xs font-medium text-[#9aa0aa]">
              Pairing bundle JSON or paimon:// link
            </label>
            <textarea
              id="pairing-bundle"
              rows={4}
              placeholder='{"url":"https://office.example.com","code":"pair_..."}'
              value={bundleText}
              onChange={(e) => setBundleText(e.target.value)}
              disabled={isFileProtocol || busy}
              className="w-full rounded-xl border border-[#353841] bg-[#131314] px-3 py-2 text-xs font-mono text-[#e3e5ea] focus:outline-none focus:ring-2 focus:ring-[#79e0c0]/40"
            />
          </div>
          <Button type="submit" variant="primary" className="w-full" disabled={isFileProtocol || busy || !bundleText.trim()}>
            <Link2 className="h-4 w-4" />
            <span>{busy ? "Pairing…" : "Pair from Bundle"}</span>
          </Button>
        </form>
      )}

      {tab === "qr" && (
        <div className="space-y-4">
          {!barcodeSupported && (
            <div className="rounded-xl border border-[#353841] bg-[#131314] p-3 text-xs text-[#9aa0aa]">
              This browser does not expose <code className="font-mono">BarcodeDetector</code>. Use{" "}
              <button
                type="button"
                onClick={() => setTab("paste")}
                className="text-[#79e0c0] underline cursor-pointer"
              >
                Paste Bundle
              </button>{" "}
              or{" "}
              <button
                type="button"
                onClick={() => setTab("url")}
                className="text-[#79e0c0] underline cursor-pointer"
              >
                URL + Code
              </button>{" "}
              instead.
            </div>
          )}

          {cameraActive && (
            <div className="overflow-hidden rounded-xl border border-[#353841] bg-black">
              <video ref={videoRef} playsInline muted className="w-full max-h-64 object-cover" />
            </div>
          )}

          <div className="flex flex-wrap gap-2">
            {!cameraActive ? (
              <Button
                type="button"
                variant="primary"
                onClick={() => void startCameraScan()}
                disabled={isFileProtocol || busy || !barcodeSupported}
                className="flex-1"
              >
                <Camera className="h-4 w-4" />
                <span>Start Camera Scan</span>
              </Button>
            ) : (
              <Button type="button" variant="outline" onClick={stopCamera} className="flex-1">
                Stop Camera
              </Button>
            )}
            <label className="inline-flex items-center justify-center gap-2 rounded-xl border border-[#353841] bg-[#24262b] px-3 py-2 text-xs font-medium text-[#e3e5ea] hover:bg-[#2d3037] cursor-pointer">
              <Upload className="h-3.5 w-3.5" />
              <span>Upload QR Image</span>
              <input
                type="file"
                accept="image/*"
                onChange={(e) => void handleQrImageUpload(e)}
                disabled={isFileProtocol || busy || !barcodeSupported}
                className="sr-only"
              />
            </label>
          </div>
        </div>
      )}

      {localError && (
        <p role="alert" className="text-xs text-[#f28b82] leading-relaxed">
          {localError}
        </p>
      )}
    </Card>
  );

  if (modal) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 overflow-y-auto">
        {card}
      </div>
    );
  }

  return (
    <div className="min-h-full flex items-center justify-center p-4 bg-[#131314]">
      {card}
    </div>
  );
}
