import type { StoredRealmProfile } from "./types";

const DB_NAME = "paimon-shell-db";
const DB_VERSION = 1;
const STORE_NAME = "realms";
const FALLBACK_KEY = "paimon-realms-fallback-v1";
export const ACTIVE_REALM_KEY = "paimon-active-realm-id";

function openRealmDb(): Promise<IDBDatabase | null> {
  if (typeof indexedDB === "undefined") return Promise.resolve(null);
  return new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {
          db.createObjectStore(STORE_NAME, { keyPath: "realmId" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

function readFallback(): StoredRealmProfile[] {
  try {
    const raw = JSON.parse(localStorage.getItem(FALLBACK_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((item) => item && typeof item.realmId === "string") : [];
  } catch {
    return [];
  }
}

function writeFallback(items: StoredRealmProfile[]): void {
  try {
    localStorage.setItem(FALLBACK_KEY, JSON.stringify(items));
  } catch {
    // ignore storage quota errors
  }
}

export async function listStoredRealms(): Promise<StoredRealmProfile[]> {
  const db = await openRealmDb();
  if (!db) return readFallback();
  return new Promise((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readonly");
      const req = tx.objectStore(STORE_NAME).getAll();
      req.onsuccess = () => {
        const items = Array.isArray(req.result) ? (req.result as StoredRealmProfile[]) : [];
        items.sort((a, b) => (a.name || a.realmId).localeCompare(b.name || b.realmId));
        resolve(items);
      };
      req.onerror = () => resolve(readFallback());
    } catch {
      resolve(readFallback());
    }
  });
}

export async function saveStoredRealm(profile: StoredRealmProfile): Promise<void> {
  const existingFallback = readFallback().filter((item) => item.realmId !== profile.realmId);
  writeFallback([...existingFallback, profile]);

  const db = await openRealmDb();
  if (!db) return;
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).put(profile);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    } catch {
      resolve();
    }
  });
}

export async function removeStoredRealm(realmId: string): Promise<void> {
  const existingFallback = readFallback().filter((item) => item.realmId !== realmId);
  writeFallback(existingFallback);

  const db = await openRealmDb();
  if (!db) return;
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).delete(realmId);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    } catch {
      resolve();
    }
  });
}

export async function clearStoredRealms(): Promise<void> {
  try {
    localStorage.removeItem(FALLBACK_KEY);
    localStorage.removeItem(ACTIVE_REALM_KEY);
  } catch {
    // ignore
  }
  const db = await openRealmDb();
  if (!db) return;
  await new Promise<void>((resolve) => {
    try {
      const tx = db.transaction(STORE_NAME, "readwrite");
      tx.objectStore(STORE_NAME).clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    } catch {
      resolve();
    }
  });
}

export function getStoredActiveRealmId(): string | null {
  try {
    return localStorage.getItem(ACTIVE_REALM_KEY) || null;
  } catch {
    return null;
  }
}

export function setStoredActiveRealmId(realmId: string | null): void {
  try {
    if (realmId) localStorage.setItem(ACTIVE_REALM_KEY, realmId);
    else localStorage.removeItem(ACTIVE_REALM_KEY);
  } catch {
    // ignore
  }
}
