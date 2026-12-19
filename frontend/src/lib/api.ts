import type { TaskEvent } from "./types";

const REMEMBER_KEY = "paimon-token-v2";
const SESSION_KEY = "paimon-token";
const REMEMBER_DAYS = 14;

export interface StoredToken {
  token: string;
  remembered: boolean;
  preserveExpiry: boolean;
}

export function readStoredToken(): StoredToken {
  let rememberedToken: { token: string; expires_at: number } | null = null;
  try {
    const raw = JSON.parse(localStorage.getItem(REMEMBER_KEY) || "null");
    if (raw && typeof raw.token === "string" && Number.isFinite(raw.expires_at) && raw.expires_at > Date.now()) {
      rememberedToken = raw;
    } else if (raw !== null) {
      localStorage.removeItem(REMEMBER_KEY);
    }
  } catch {
    try {
      localStorage.removeItem(REMEMBER_KEY);
    } catch {
      // ignore storage failure
    }
  }

  let sessionToken = "";
  try {
    sessionToken = sessionStorage.getItem(SESSION_KEY) || "";
  } catch {
    sessionToken = "";
  }

  const token = sessionToken || rememberedToken?.token || "";
  const remembered = Boolean(rememberedToken && (!sessionToken || rememberedToken.token === sessionToken));
  return {
    token,
    remembered,
    preserveExpiry: Boolean(rememberedToken && remembered),
  };
}

export function persistToken(token: string, remember: boolean, preserveExpiry: boolean): void {
  try {
    sessionStorage.setItem(SESSION_KEY, token);
  } catch {
    // ignore
  }
  if (remember) {
    if (!preserveExpiry) {
      try {
        localStorage.setItem(
          REMEMBER_KEY,
          JSON.stringify({ token, expires_at: Date.now() + REMEMBER_DAYS * 86_400_000 }),
        );
      } catch {
        // ignore
      }
    }
  } else {
    try {
      localStorage.removeItem(REMEMBER_KEY);
    } catch {
      // ignore
    }
  }
}

export function clearStoredTokens(): void {
  try {
    sessionStorage.removeItem(SESSION_KEY);
  } catch {
    // ignore
  }
  try {
    localStorage.removeItem(REMEMBER_KEY);
  } catch {
    // ignore
  }
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export function normalizeRealmUrl(raw: string): string {
  const trimmed = String(raw || "").trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return "";
    return `${parsed.origin}${parsed.pathname.replace(/\/+$/, "")}`.replace(/\/+$/, "");
  } catch {
    return "";
  }
}

export function buildRealmApiUrl(baseUrl: string, path: string): string {
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  const cleanBase = normalizeRealmUrl(baseUrl);
  if (!cleanBase) return `/api${cleanPath}`;
  if (typeof window !== "undefined" && cleanBase === window.location.origin) {
    return `/api${cleanPath}`;
  }
  return `${cleanBase}/api${cleanPath}`;
}

export async function publicApiRequest<T>(
  baseUrl: string,
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const response = await fetch(buildRealmApiUrl(baseUrl, path), {
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    cache: "no-store",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(
      typeof data.error === "string" && data.error ? data.error : `Request failed (${response.status})`,
      response.status,
    );
  }
  return data as T;
}

export async function apiRequest<T>(
  path: string,
  token: string,
  options: RequestInit = {},
  onUnauthorized?: () => void,
  baseUrl = "",
): Promise<T> {
  const response = await fetch(buildRealmApiUrl(baseUrl, path), {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
    cache: "no-store",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && onUnauthorized) {
      onUnauthorized();
    }
    throw new ApiError(
      typeof data.error === "string" && data.error ? data.error : `Request failed (${response.status})`,
      response.status,
    );
  }
  return data as T;
}

export function newId(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((v) => v.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function contrastColor(hex: string): string {
  const match = /^#([0-9a-fA-F]{6})$/.exec(hex.trim());
  if (!match) return "#ffffff";
  const parts = match[1].match(/../g) || ["5b", "5f", "66"];
  const [r, g, b] = parts
    .map((p) => parseInt(p, 16) / 255)
    .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  const luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return luminance > 0.179 ? "#101820" : "#ffffff";
}

export function formatElapsed(createdAt?: string, now = Date.now()): string {
  const start = Date.parse(createdAt || "");
  const seconds = Number.isFinite(start) ? Math.max(0, Math.floor((now - start) / 1000)) : 0;
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return minutes ? `${minutes}m ${remainder}s` : `${remainder}s`;
}

export function formatProgress(events: TaskEvent[], createdAt?: string, now = Date.now()) {
  const progress = [...(events || [])]
    .reverse()
    .find((event) => event && event.type === "worker.progress" && event.payload);
  const payload = progress ? progress.payload : {};
  let stage = "Starting up";
  if (payload.stage === "thinking") stage = "Thinking";
  else if (payload.stage === "tool") stage = `Running ${String(payload.tool || "tool")}`;
  else if (payload.stage === "summarizing") {
    stage = payload.tool ? `Summarizing ${String(payload.tool)}` : "Summarizing result";
  }
  const elapsed = formatElapsed(createdAt, now);
  return { elapsed, stage, message: `${stage} · ${elapsed}` };
}

export function formatTime(iso?: string | null): string {
  if (!iso) return "";
  const ts = new Date(iso);
  return Number.isNaN(ts.getTime()) ? String(iso) : ts.toLocaleString();
}
