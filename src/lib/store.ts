import { create } from "zustand";
import { planParts, totalDuration } from "./video/batch";
import {
  DEFAULT_FREEZE_MIN,
  DEFAULT_MAX_PART_SECONDS,
  DEFAULT_TARGET_HEIGHT,
  type Clip,
  type Job,
  type LogEntry,
  type LogLevel,
  type Manifest,
  type MergedReel,
  type PlannedPart,
  type Settings,
  clipFingerprintMap,
  fingerprint,
  isVideoFile,
  sourcePathOf,
} from "./video/types";
import { isOwnOutput } from "./video/own-output";
import { mapPool, probeFile, sortClips } from "./video/probe";
import { detectFreezes, preflightScan, verifyClip } from "./video/inspect";
import { coveredFromManifest, isCovered, mergePart } from "./video/merge";
import { buildSampleFiles } from "./video/samples";
import {
  clearPersistedStudio,
  loadPersistedStudio,
  savePersistedStudio,
} from "./video/persistent-store";

const SETTINGS_KEY = "rushes.settings.v2";

export const defaultSettings = (): Settings => ({
  maxPartSeconds: DEFAULT_MAX_PART_SECONDS,
  targetHeight: DEFAULT_TARGET_HEIGHT,
  freezeMinDuration: DEFAULT_FREEZE_MIN,
  skipPreflight: false,
  rebuild: false,
  outputBase: "merged.webm",
});

function readLocalJson<T>(key: string): T | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function writeLocalJson(key: string, value: unknown) {
  if (typeof window === "undefined") return;
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* quota */
  }
}

function emptyManifest(): Manifest {
  return { parts: {} };
}

type StudioState = {
  clips: Clip[];
  selectedId: string | null;
  settings: Settings;
  manifest: Manifest;
  job: Job | null;
  abort: AbortController | null;
  logs: LogEntry[];
  reels: MergedReel[];
  hydrated: boolean;
  hydrate: () => Promise<void>;
  clearAll: () => Promise<void>;
  log: (level: LogLevel, message: string) => void;
  clearLogs: () => void;
  setSettings: (patch: Partial<Settings>) => void;
  select: (id: string | null) => void;
  toggleExcluded: (id: string) => void;
  removeClip: (id: string) => void;
  clearBin: () => void;
  ingestFiles: (files: File[]) => Promise<void>;
  loadSamples: () => Promise<void>;
  runVerify: () => Promise<void>;
  runFreezeScan: () => Promise<void>;
  runMerge: () => Promise<void>;
  cancelJob: () => void;
  downloadReel: (reel: MergedReel) => void;
};

let logSeq = 0;

/** The user's own part length while the samples' short cap is active; null otherwise. */
let capBeforeSamples: number | null = null;

function pendingClips(clips: Clip[], manifest: Manifest, rebuild: boolean): Clip[] {
  if (rebuild) return clips.filter((c) => !c.excluded && c.duration > 0);
  const covered = coveredFromManifest(manifest);
  return clips.filter((c) => !c.excluded && c.duration > 0 && !isCovered(c, covered));
}

/** Clips that went into existing reels but are not loaded now. A rebuild would drop them. */
function missingFromRebuild(clips: Clip[], manifest: Manifest): string[] {
  const loaded = clips.filter((c) => !c.excluded && c.duration > 0);
  const missing: string[] = [];
  for (const part of Object.values(manifest.parts)) {
    for (const [key, value] of Object.entries(part.clips)) {
      const one = coveredFromManifest({ parts: { one: { clips: { [key]: value } } } });
      if (!loaded.some((c) => isCovered(c, one))) missing.push(key.split("::")[0]!);
    }
  }
  return missing;
}

function chronologyConflict(
  clips: Clip[],
  manifest: Manifest,
  rebuild: boolean,
): {
  earliestPending: number;
  latestExisting: number;
} | null {
  if (rebuild) return null;
  const pending = pendingClips(clips, manifest, false);
  if (!pending.length) return null;
  const earliestPending = Math.min(...pending.map((c) => c.creationTime));
  const ends = Object.values(manifest.parts)
    .map((p) => p.endCreationTime)
    .filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  if (!ends.length) return null;
  const latestExisting = Math.max(...ends);
  return earliestPending < latestExisting ? { earliestPending, latestExisting } : null;
}

export function plannedFrom(state: {
  clips: Clip[];
  settings: Settings;
  manifest: Manifest;
}): PlannedPart[] {
  const pending = pendingClips(state.clips, state.manifest, state.settings.rebuild);
  const maxExisting = state.settings.rebuild
    ? 0
    : Object.keys(state.manifest.parts).reduce((m, k) => Math.max(m, Number(k) || 0), 0);
  return planParts(pending, state.settings.maxPartSeconds, maxExisting + 1);
}

function revokeReels(reels: MergedReel[]) {
  for (const reel of reels) URL.revokeObjectURL(reel.url);
}

export const useStudio = create<StudioState>((set, get) => ({
  clips: [],
  selectedId: null,
  settings: defaultSettings(),
  manifest: { parts: {} },
  job: null,
  abort: null,
  logs: [],
  reels: [],
  hydrated: false,

  hydrate: async () => {
    if (get().hydrated) return;
    const savedSettings = readLocalJson<Partial<Settings>>(SETTINGS_KEY);
    const settings = { ...defaultSettings(), ...(savedSettings ?? {}) };
    set({ hydrated: true, settings, manifest: emptyManifest(), reels: [] });
    try {
      const persisted = await loadPersistedStudio(settings.outputBase);
      if (!persisted) return;
      set({ manifest: persisted.manifest, reels: persisted.reels });
      get().log(
        "ok",
        `Restored ${persisted.reels.length} reel(s) from this browser's saved output.`,
      );
    } catch (err) {
      get().log(
        "warn",
        `Could not restore saved reels: ${err instanceof Error ? err.message : "error"}. Current session is still usable.`,
      );
    }
  },

  clearAll: async () => {
    const state = get();
    if (state.job) return;
    for (const clip of state.clips) URL.revokeObjectURL(clip.objectUrl);
    revokeReels(state.reels);
    try {
      await clearPersistedStudio();
    } catch (err) {
      state.log(
        "error",
        `Could not clear saved output: ${err instanceof Error ? err.message : "error"}`,
      );
      return;
    }
    set({
      clips: [],
      selectedId: null,
      reels: [],
      manifest: emptyManifest(),
      settings:
        capBeforeSamples == null
          ? get().settings
          : { ...get().settings, maxPartSeconds: capBeforeSamples },
    });
    capBeforeSamples = null;
    state.log("info", "Bin, saved reels, and in-session merge history cleared.");
  },

  log: (level, message) => {
    const entry: LogEntry = { id: `l${++logSeq}`, level, message, at: Date.now() };
    set((s) => ({ logs: [...s.logs.slice(-120), entry] }));
  },

  clearLogs: () => set({ logs: [] }),

  setSettings: (patch) => {
    const current = get();
    const changingBase =
      patch.outputBase != null && patch.outputBase !== current.settings.outputBase;
    if (changingBase && current.job) {
      current.log("warn", "Finish or cancel the current job before switching the output name.");
      return;
    }

    const settings = { ...current.settings, ...patch };
    if (patch.maxPartSeconds != null) capBeforeSamples = null;
    writeLocalJson(SETTINGS_KEY, {
      ...settings,
      maxPartSeconds: capBeforeSamples ?? settings.maxPartSeconds,
    });

    if (changingBase) {
      // Each output target has its own saved manifest/reel set in IndexedDB.
      // Apply the new settings before loading, otherwise the guard below would
      // compare the old in-memory target against itself and silently drop the
      // restored output. Clear the previous target's reels immediately so a
      // merge started during the load cannot mix the two output sets.
      revokeReels(current.reels);
      set({ settings, manifest: emptyManifest(), reels: [] });
      void loadPersistedStudio(settings.outputBase)
        .then((persisted) => {
          const after = get();
          if (after.settings.outputBase !== settings.outputBase) {
            // A newer switch won; release object URLs created for this one.
            revokeReels(persisted?.reels ?? []);
            return;
          }
          set({
            manifest: persisted?.manifest ?? emptyManifest(),
            reels: persisted?.reels ?? [],
          });
          after.log(
            "info",
            persisted
              ? `Loaded ${persisted.reels.length} saved reel(s) for "${settings.outputBase}".`
              : `No saved output for "${settings.outputBase}" yet.`,
          );
        })
        .catch((err) => {
          const after = get();
          if (after.settings.outputBase !== settings.outputBase) return;
          set({ manifest: emptyManifest(), reels: [] });
          after.log(
            "warn",
            `Could not load saved output for "${settings.outputBase}": ${err instanceof Error ? err.message : "error"}.`,
          );
        });
      return;
    }
    set({ settings });
  },

  select: (id) => set({ selectedId: id }),

  toggleExcluded: (id) =>
    set((s) => ({
      clips: s.clips.map((c) => (c.id === id ? { ...c, excluded: !c.excluded } : c)),
    })),

  removeClip: (id) => {
    const clip = get().clips.find((c) => c.id === id);
    if (clip) URL.revokeObjectURL(clip.objectUrl);
    set((s) => ({
      clips: s.clips.filter((c) => c.id !== id),
      selectedId: s.selectedId === id ? null : s.selectedId,
    }));
  },

  clearBin: () => {
    const state = get();
    if (state.job) return;
    for (const c of state.clips) URL.revokeObjectURL(c.objectUrl);
    // Keep the manifest and reels: without them the next splice would start
    // again at part 1 and overwrite the saved output.
    set({ clips: [], selectedId: null });
    state.log("info", "Bin cleared. Saved reels were kept.");
  },

  ingestFiles: async (files) => {
    const { settings, log } = get();
    const incoming = files.filter((f) => isVideoFile(f));
    if (!incoming.length) {
      log("warn", "No browser-playable video candidates in that selection.");
      return;
    }

    const existing = new Set(get().clips.map((c) => fingerprint(c)));
    const skippedOwn: string[] = [];
    const skippedDup: string[] = [];
    const unique: File[] = [];
    for (const f of incoming) {
      if (isOwnOutput(f.name, settings.outputBase)) {
        skippedOwn.push(f.name);
        continue;
      }
      const key = fingerprint({
        name: f.name,
        sourcePath: sourcePathOf(f),
        size: f.size,
        lastModified: f.lastModified,
      });
      if (existing.has(key)) {
        skippedDup.push(f.name);
        continue;
      }
      existing.add(key);
      unique.push(f);
    }

    if (skippedOwn.length) {
      log(
        "info",
        `Excluded ${skippedOwn.length} file(s) that look like this studio's own previous output.`,
      );
    }
    if (skippedDup.length) {
      log("info", `Skipped ${skippedDup.length} duplicate clip(s) already in the bin.`);
    }
    if (!unique.length) {
      if (!skippedOwn.length && !skippedDup.length) log("warn", "Nothing new to ingest.");
      return;
    }

    const abort = new AbortController();
    set({ job: { kind: "probe", progress: 0, label: "Reading timestamps…" }, abort });
    log("info", "Reading embedded timestamps to determine chronological order...");

    let done = 0;
    const results = await mapPool(unique, 3, async (file) => {
      if (abort.signal.aborted) return null;
      try {
        const clip = await probeFile(file);
        done += 1;
        set({
          job: {
            kind: "probe",
            progress: done / unique.length,
            label: `Read ${file.name}`,
          },
        });
        return clip;
      } catch (err) {
        done += 1;
        log(
          "warn",
          `Skipping '${file.name}': failed to open (${err instanceof Error ? err.message : "error"})`,
        );
        return null;
      }
    });

    if (abort.signal.aborted) {
      for (const clip of results) if (clip) URL.revokeObjectURL(clip.objectUrl);
      set({ job: null, abort: null });
      return;
    }

    const probed = results.filter((c): c is Clip => c != null);
    const merged = sortClips([...get().clips, ...probed]);
    const stats = {
      metadata: probed.filter((c) => c.timestampSource === "metadata").length,
      fallback: probed.filter((c) => c.timestampSource === "file-modified").length,
    };
    for (const c of probed) {
      if (c.timestampSource === "file-modified") {
        log("warn", `No embedded timestamp for '${c.name}', using file-modified time instead.`);
      }
    }
    log(
      "ok",
      `Found ${probed.length} clip(s) (${stats.metadata} with embedded timestamps, ${stats.fallback} using file-modified time).`,
    );
    set({
      clips: merged,
      job: null,
      abort: null,
      selectedId: get().selectedId ?? probed[0]?.id ?? null,
    });
  },

  loadSamples: async () => {
    const abort = new AbortController();
    set({ job: { kind: "samples", progress: 0, label: "Exposing sample rushes…" }, abort });
    get().log("info", "Generating five sample rushes (one contains a 6s static hold)…");
    try {
      const files = await buildSampleFiles((done, total, name) => {
        set({
          job: {
            kind: "samples",
            progress: total ? done / total : 0,
            label: name === "done" ? "Probing samples…" : `Recording ${name}`,
          },
        });
      });
      if (abort.signal.aborted) {
        set({ job: null, abort: null });
        return;
      }
      // Session-only: the demo cap must not replace the saved part length.
      capBeforeSamples ??= get().settings.maxPartSeconds;
      set((s) => ({ settings: { ...s.settings, maxPartSeconds: 10 } }));
      get().log(
        "info",
        "Part length set to 10s so these shorts split into reels. Change it anytime in settings.",
      );
      await get().ingestFiles(files);
    } catch (err) {
      get().log(
        "error",
        `Could not build samples: ${err instanceof Error ? err.message : "error"}`,
      );
      set({ job: null, abort: null });
    }
  },

  runVerify: async () => {
    const clips = get().clips.filter((c) => !c.excluded);
    if (!clips.length) {
      get().log("warn", "Bin is empty.");
      return;
    }
    const abort = new AbortController();
    set({ job: { kind: "verify", progress: 0, label: "Verifying clips…" }, abort });
    get().log("info", `Spot-checking ${clips.length} clip(s) for browser decode/seek problems…`);
    let problems = 0;
    for (let i = 0; i < clips.length; i++) {
      if (abort.signal.aborted) break;
      const clip = clips[i]!;
      set({
        job: { kind: "verify", progress: i / clips.length, label: `Verify ${clip.name}` },
      });
      const issue = await verifyClip(clip.objectUrl);
      set((s) => ({
        clips: s.clips.map((c) =>
          c.id === clip.id
            ? {
                ...c,
                verified: issue ? "problem" : "clean",
                issues: issue ? [issue] : [],
              }
            : c,
        ),
      }));
      if (issue) {
        problems += 1;
        get().log("error", `${clip.name}: ${issue}`);
      }
    }
    if (!abort.signal.aborted) {
      if (!problems) get().log("ok", `All ${clips.length} clip(s) passed the browser spot check.`);
      else get().log("warn", `${problems} of ${clips.length} clip(s) have a decode/seek problem.`);
    }
    set({ job: null, abort: null });
  },

  runFreezeScan: async () => {
    const clips = get().clips.filter((c) => !c.excluded);
    if (!clips.length) {
      get().log("warn", "Bin is empty.");
      return;
    }
    const min = get().settings.freezeMinDuration;
    const abort = new AbortController();
    set({ job: { kind: "freezes", progress: 0, label: "Scanning for stillness…" }, abort });
    get().log(
      "info",
      `Diagnostic only: scanning ${clips.length} clip(s) for near-static picture spans of ${min.toFixed(0)}s or longer. These are not confirmed freezes.`,
    );
    let hit = 0;
    let staticSec = 0;
    for (let i = 0; i < clips.length; i++) {
      if (abort.signal.aborted) break;
      const clip = clips[i]!;
      set({
        job: { kind: "freezes", progress: i / clips.length, label: `Stillness ${clip.name}` },
      });
      const freezes = await detectFreezes(clip.objectUrl, min);
      set((s) => ({
        clips: s.clips.map((c) => (c.id === clip.id ? { ...c, freezes } : c)),
      }));
      if (freezes.length) {
        hit += 1;
        for (const f of freezes) {
          staticSec += f.duration;
          const mins = Math.floor(f.start / 60);
          const secs = Math.floor(f.start % 60);
          get().log(
            "warn",
            `${clip.name}: picture nearly unchanged for ${Math.round(f.duration)}s starting at ${mins}m${String(secs).padStart(2, "0")}s`,
          );
        }
      }
    }
    if (!abort.signal.aborted) {
      if (!hit) get().log("ok", `No near-static spans of ${min.toFixed(0)}s or longer found.`);
      else
        get().log(
          "warn",
          `${hit} of ${clips.length} clip(s) contain near-static spans (~${(staticSec / 60).toFixed(1)} total minutes). This does not mean the recordings froze.`,
        );
    }
    set({ job: null, abort: null });
  },

  runMerge: async () => {
    const state = get();
    if (state.job) return;

    if (state.settings.rebuild) {
      const missing = missingFromRebuild(state.clips, state.manifest);
      if (missing.length) {
        state.log(
          "error",
          `Rebuild stopped: your saved reels contain ${missing.length} clip(s) that are not loaded (${missing.slice(0, 5).join(", ")}${missing.length > 5 ? ", …" : ""}). Rebuilding would delete that footage. Load them too, or choose a different output name in settings.`,
        );
        return;
      }
    }

    const conflict = chronologyConflict(state.clips, state.manifest, state.settings.rebuild);
    if (conflict) {
      state.log(
        "error",
        "A newly added clip belongs earlier than an already merged part. Appending it would break chronological order. Enable “Rebuild from scratch” and load the full source set before splicing.",
      );
      return;
    }

    const parts = plannedFrom(state);
    if (!parts.length) {
      state.log(
        "info",
        "Nothing new to merge — all found clips are already covered in this session.",
      );
      return;
    }

    const abort = new AbortController();
    const pending = parts.flatMap((p) => p.clips);

    if (!state.settings.skipPreflight) {
      set({ job: { kind: "preflight", progress: 0, label: "Pre-flight check…" }, abort });
      state.log(
        "info",
        `Pre-flight check: spot-checking ${pending.length} new clip(s) for blocking decode/truncation problems…`,
      );
      const problems: { name: string; issues: string[] }[] = [];
      for (let i = 0; i < pending.length; i++) {
        if (abort.signal.aborted) {
          set({ job: null, abort: null });
          return;
        }
        const clip = pending[i]!;
        set({
          job: {
            kind: "preflight",
            progress: i / pending.length,
            label: `Pre-flight ${clip.name}`,
          },
        });
        const { issues } = await preflightScan(clip.objectUrl);
        set((s) => ({
          clips: s.clips.map((c) =>
            c.id === clip.id ? { ...c, issues, verified: issues.length ? "problem" : "clean" } : c,
          ),
        }));
        if (issues.length) problems.push({ name: clip.name, issues });
      }
      if (problems.length) {
        state.log(
          "error",
          `Pre-flight check FAILED — ${problems.length} of ${pending.length} clip(s) have a blocking problem. Stopping before merging.`,
        );
        for (const p of problems) {
          for (const issue of p.issues) state.log("error", `  ${p.name}: ${issue}`);
        }
        state.log(
          "info",
          "Fix, exclude, or remove the affected clip(s), then splice again. Nothing new was written.",
        );
        set({ job: null, abort: null });
        return;
      }
      state.log("ok", "Pre-flight check passed — no blocking browser decode problems found.");
    }

    // Browser MediaRecorder encodes in real time and keeps a complete part in
    // memory until it is ready to download. Warn before unusually large parts.
    const bitsPerSecond = state.settings.targetHeight >= 1080 ? 8_160_000 : 4_660_000;
    for (const part of parts) {
      const estimatedBytes = (part.duration * bitsPerSecond) / 8;
      if (estimatedBytes > 500 * 1024 * 1024) {
        state.log(
          "warn",
          `Part ${part.partNumber} may use about ${(estimatedBytes / 1024 ** 3).toFixed(1)} GB while encoding in browser memory. The bundled local Python/FFmpeg script is safer for large reels.`,
        );
      }
    }

    set({ job: { kind: "merge", progress: 0, label: "Splicing reels…" }, abort });

    const rebuilding = state.settings.rebuild;
    const manifest: Manifest = rebuilding
      ? emptyManifest()
      : { ...state.manifest, parts: { ...state.manifest.parts } };
    const baseReels = rebuilding ? [] : [...state.reels];

    // A rebuild is transactional in the browser: keep the previous downloadable
    // reels/manifest alive until every replacement part succeeds. Incremental
    // runs still commit each finished part so useful work survives a later error.
    const written: MergedReel[] = [];
    try {
      for (let i = 0; i < parts.length; i++) {
        if (abort.signal.aborted) throw new DOMException("Aborted", "AbortError");
        const part = parts[i]!;
        state.log("info", `Writing ${part.clips.length} clip(s) into part ${part.partNumber}…`);
        for (const c of part.clips) state.log("info", `  - ${c.name}`);
        const reel = await mergePart(part, {
          targetHeight: state.settings.targetHeight,
          outputBase: state.settings.outputBase,
          signal: abort.signal,
          onHiddenChange: (hidden) => {
            const job = get().job;
            if (job?.kind !== "merge") return;
            set({
              job: {
                ...job,
                label: hidden ? "Paused. Come back to this tab to continue." : "Splicing reels…",
              },
            });
          },
          onProgress: (p) => {
            const completed = p.clipIndex + p.fraction;
            const inner = p.clipCount ? completed / p.clipCount : 0;
            set({
              job: {
                kind: "merge",
                progress: (i + inner) / parts.length,
                label: `Part ${p.partNumber} · ${p.clipName}`,
              },
            });
          },
        });
        written.push(reel);
        const creationTimes = part.clips.map((c) => c.creationTime);
        manifest.parts[String(part.partNumber)] = {
          filename: reel.filename,
          clips: clipFingerprintMap(part.clips),
          startCreationTime: Math.min(...creationTimes),
          endCreationTime: Math.max(...creationTimes),
        };
        if (!rebuilding) {
          const nextReels = [...baseReels, ...written];
          set({ manifest, reels: nextReels });
          try {
            await savePersistedStudio(manifest, nextReels, state.settings.outputBase);
          } catch (err) {
            state.log(
              "warn",
              `Reel is ready but could not be saved for reload: ${err instanceof Error ? err.message : "error"}`,
            );
          }
        }
        state.log("ok", `Wrote ${reel.filename}`);
      }

      if (rebuilding) {
        revokeReels(state.reels);
        set({ manifest, reels: [...written] });
        // A rebuild replaces the old manifest and reels, so persist the
        // replacements; otherwise a reload would resurrect the stale output.
        try {
          await savePersistedStudio(manifest, written, state.settings.outputBase);
        } catch (err) {
          state.log(
            "warn",
            `Reels are ready but could not be saved for reload: ${err instanceof Error ? err.message : "error"}`,
          );
        }
      }
      set({ job: { kind: "merge", progress: 1, label: "Complete" } });
      state.log("ok", `Spliced ${written.length} reel(s). Download them from the output rail.`);
    } catch (err) {
      if (rebuilding) {
        // The old state was never replaced, so only dispose the failed rebuild's
        // newly-created Object URLs.
        revokeReels(written);
      }
      if (err instanceof DOMException && err.name === "AbortError") {
        state.log("warn", "Merge cancelled.");
      } else {
        state.log("error", `Merge failed: ${err instanceof Error ? err.message : "error"}`);
      }
    } finally {
      set({ job: null, abort: null });
    }
  },

  cancelJob: () => {
    get().abort?.abort();
    get().log("warn", "Cancellation requested.");
  },

  downloadReel: (reel) => {
    const a = document.createElement("a");
    a.href = reel.url;
    a.download = reel.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  },
}));

export function usePlan(): PlannedPart[] {
  const clips = useStudio((s) => s.clips);
  const settings = useStudio((s) => s.settings);
  const manifest = useStudio((s) => s.manifest);
  return plannedFrom({ clips, settings, manifest });
}

export function useBinStats() {
  const clips = useStudio((s) => s.clips);
  const active = clips.filter((c) => !c.excluded);
  return {
    count: clips.length,
    active: active.length,
    duration: totalDuration(active),
    excluded: clips.length - active.length,
  };
}
