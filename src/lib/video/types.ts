export const VIDEO_EXTENSIONS = [".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"] as const;

export const DEFAULT_MAX_PART_SECONDS = 1200;
export const DEFAULT_TARGET_HEIGHT = 1080;
export const DEFAULT_FREEZE_MIN = 5;

export type TimestampSource = "metadata" | "file-modified";

/**
 * A period where sampled frames were nearly unchanged. This is deliberately
 * not called a confirmed "freeze": normal screen inactivity, a paused game,
 * or simply not moving the mouse can produce the same signal.
 */
export type FreezeSpan = {
  start: number;
  duration: number;
};

export type Clip = {
  id: string;
  file: File;
  name: string;
  /** Relative path from a directory picker when available, otherwise name. */
  sourcePath: string;
  size: number;
  lastModified: number;
  objectUrl: string;
  duration: number;
  width: number;
  height: number;
  creationTime: number;
  timestampSource: TimestampSource;
  thumbnail: string | null;
  excluded: boolean;
  /** Blocking/structural verification issues only. */
  issues: string[];
  /** Near-static picture spans; diagnostic only and never merge-blocking. */
  freezes: FreezeSpan[];
  verified: "idle" | "clean" | "problem";
};

export type PlannedPart = {
  partNumber: number;
  clips: Clip[];
  duration: number;
};

export type Settings = {
  maxPartSeconds: number;
  targetHeight: 720 | 1080;
  freezeMinDuration: number;
  skipPreflight: boolean;
  rebuild: boolean;
  outputBase: string;
};

export type ManifestClipFingerprint = {
  size: number;
  lastModified: number;
  creationTime: number;
};

export type ManifestPart = {
  filename: string;
  clips: Record<string, ManifestClipFingerprint | number>;
  startCreationTime?: number;
  endCreationTime?: number;
};

export type Manifest = {
  parts: Record<string, ManifestPart>;
};

export type MergedReel = {
  partNumber: number;
  filename: string;
  blob: Blob;
  url: string;
  duration: number;
  clipNames: string[];
};

export type LogLevel = "info" | "warn" | "ok" | "error";

export type LogEntry = {
  id: string;
  level: LogLevel;
  message: string;
  at: number;
};

export type JobKind = "probe" | "samples" | "verify" | "freezes" | "preflight" | "merge";

export type Job = {
  kind: JobKind;
  progress: number;
  label: string;
};

export function sourcePathOf(file: File): string {
  return file.webkitRelativePath || file.name;
}

export function isVideoFile(file: File): boolean {
  const name = file.name.toLowerCase();
  if (VIDEO_EXTENSIONS.some((ext) => name.endsWith(ext))) return true;
  return file.type.startsWith("video/");
}

export function fingerprint(item: {
  name: string;
  size: number;
  lastModified?: number;
  sourcePath?: string;
}): string {
  return `${item.sourcePath || item.name}::${item.size}::${item.lastModified ?? 0}`;
}

export function clipFingerprintMap(clips: Clip[]): Record<string, ManifestClipFingerprint> {
  const out: Record<string, ManifestClipFingerprint> = {};
  for (const c of clips) {
    // Keyed by fingerprint, not path: two cards can both contain GX010001.MP4.
    out[fingerprint(c)] = {
      size: c.size,
      lastModified: c.lastModified,
      creationTime: c.creationTime,
    };
  }
  return out;
}
