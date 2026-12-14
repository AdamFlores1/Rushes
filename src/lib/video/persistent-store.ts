import type { Manifest, ManifestClipFingerprint, ManifestPart, MergedReel } from "./types";

const DB_NAME = "rushes-store-v1";
const DB_VERSION = 2;
const REEL_STORE = "reels";
const STATE_STORE = "state";

type StoredReel = {
  key: string;
  outputBase: string;
  partNumber: number;
  filename: string;
  blob: Blob;
  duration: number;
  clipNames: string[];
};

type StoredState = {
  key: string;
  value: Manifest;
};

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === "undefined") {
      reject(new Error("Persistent storage is not available in this browser."));
      return;
    }
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(REEL_STORE))
        db.createObjectStore(REEL_STORE, { keyPath: "key" });
      if (!db.objectStoreNames.contains(STATE_STORE))
        db.createObjectStore(STATE_STORE, { keyPath: "key" });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () =>
      reject(request.error ?? new Error("Could not open persistent storage."));
  });
}

function txDone(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onabort = () => reject(tx.error ?? new Error("Storage transaction aborted."));
    tx.onerror = () => reject(tx.error ?? new Error("Storage transaction failed."));
  });
}

function reqDone<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Storage request failed."));
  });
}

function reelKey(outputBase: string, partNumber: number, filename: string): string {
  return `${outputBase}::${partNumber}::${filename}`;
}

function prefixOf(outputBase: string): string {
  return `${outputBase}::`;
}

function normalizeManifest(value: StoredState["value"] | undefined): Manifest {
  const parts: Record<string, ManifestPart> = {};
  if (!value || typeof value !== "object" || !value.parts) return { parts };
  for (const [partNumber, part] of Object.entries(value.parts)) {
    const clips: Record<string, ManifestClipFingerprint | number> = {};
    for (const [path, fingerprint] of Object.entries(part.clips ?? {})) {
      if (typeof fingerprint === "number") clips[path] = fingerprint;
      else if (fingerprint && typeof fingerprint === "object") {
        clips[path] = {
          size: Number(fingerprint.size) || 0,
          lastModified: Number(fingerprint.lastModified) || 0,
          creationTime: Number(fingerprint.creationTime) || 0,
        };
      }
    }
    parts[partNumber] = {
      filename: String(part.filename ?? ""),
      clips,
      startCreationTime:
        typeof part.startCreationTime === "number" ? part.startCreationTime : undefined,
      endCreationTime: typeof part.endCreationTime === "number" ? part.endCreationTime : undefined,
    };
  }
  return { parts };
}

export async function loadPersistedStudio(
  outputBase: string,
): Promise<{ manifest: Manifest; reels: MergedReel[] } | null> {
  const db = await openDb();
  try {
    const tx = db.transaction([STATE_STORE, REEL_STORE], "readonly");
    const stateRequest = tx.objectStore(STATE_STORE).get(outputBase) as IDBRequest<
      StoredState | undefined
    >;
    const reelRequest = tx.objectStore(REEL_STORE).getAll() as IDBRequest<StoredReel[]>;
    const [state, stored] = await Promise.all([reqDone(stateRequest), reqDone(reelRequest)]);
    await txDone(tx);

    const manifest = normalizeManifest(state?.value);
    const reels: MergedReel[] = stored
      .filter((item) => item.outputBase === outputBase)
      .sort((a, b) => a.partNumber - b.partNumber || a.filename.localeCompare(b.filename))
      .map((item) => ({
        partNumber: item.partNumber,
        filename: item.filename,
        blob: item.blob,
        url: URL.createObjectURL(item.blob),
        duration: item.duration,
        clipNames: item.clipNames,
      }));

    if (!state && reels.length === 0) return null;
    const trusted = Object.entries(manifest.parts).some(([partNumber, part]) =>
      reels.some(
        (reel) => reel.filename === part.filename && String(reel.partNumber) === String(partNumber),
      ),
    );
    return trusted ? { manifest, reels } : { manifest: { parts: {} }, reels: [] };
  } finally {
    db.close();
  }
}

export async function savePersistedStudio(
  manifest: Manifest,
  reels: MergedReel[],
  outputBase: string,
): Promise<void> {
  const db = await openDb();
  try {
    const tx = db.transaction([STATE_STORE, REEL_STORE], "readwrite");
    const stateStore = tx.objectStore(STATE_STORE);
    const reelStore = tx.objectStore(REEL_STORE);
    const prefix = prefixOf(outputBase);
    const known = new Set(reels.map((reel) => reelKey(outputBase, reel.partNumber, reel.filename)));
    const existing = await reqDone(reelStore.getAllKeys() as IDBRequest<IDBValidKey[]>);
    for (const key of existing) {
      const text = String(key);
      if (text.startsWith(prefix) && !known.has(text)) reelStore.delete(key);
    }
    for (const reel of reels) {
      const stored: StoredReel = {
        key: reelKey(outputBase, reel.partNumber, reel.filename),
        outputBase,
        partNumber: reel.partNumber,
        filename: reel.filename,
        blob: reel.blob,
        duration: reel.duration,
        clipNames: reel.clipNames,
      };
      reelStore.put(stored);
    }
    stateStore.put({ key: outputBase, value: manifest } satisfies StoredState);
    await txDone(tx);
  } finally {
    db.close();
  }
}

export async function clearPersistedStudio(outputBase?: string): Promise<void> {
  const db = await openDb();
  try {
    const tx = db.transaction([STATE_STORE, REEL_STORE], "readwrite");
    if (!outputBase) {
      tx.objectStore(STATE_STORE).clear();
      tx.objectStore(REEL_STORE).clear();
    } else {
      tx.objectStore(STATE_STORE).delete(outputBase);
      const prefix = prefixOf(outputBase);
      const existing = await reqDone(
        tx.objectStore(REEL_STORE).getAllKeys() as IDBRequest<IDBValidKey[]>,
      );
      for (const key of existing) {
        if (String(key).startsWith(prefix)) tx.objectStore(REEL_STORE).delete(key);
      }
    }
    await txDone(tx);
  } finally {
    db.close();
  }
}
