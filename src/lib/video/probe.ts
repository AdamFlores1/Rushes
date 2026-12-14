import { readEmbeddedCreationTime } from "./mp4-creation-time";
import { sourcePathOf, type Clip } from "./types";

function loadVideo(url: string, timeoutMs = 15_000): Promise<HTMLVideoElement> {
  return new Promise((resolve, reject) => {
    const video = document.createElement("video");
    video.preload = "auto";
    video.muted = true;
    video.playsInline = true;

    const timer = window.setTimeout(() => {
      cleanup();
      reject(new Error("Timed out while opening video"));
    }, timeoutMs);
    const onError = () => {
      cleanup();
      reject(new Error("Could not decode video"));
    };
    const onReady = () => {
      cleanup();
      resolve(video);
    };
    const cleanup = () => {
      window.clearTimeout(timer);
      video.removeEventListener("loadedmetadata", onReady);
      video.removeEventListener("error", onError);
    };

    video.addEventListener("loadedmetadata", onReady);
    video.addEventListener("error", onError);
    video.src = url;
    video.load();
  });
}

function waitSeeked(video: HTMLVideoElement, t: number, timeoutMs = 4000): Promise<void> {
  return new Promise((resolve, reject) => {
    if (!Number.isFinite(t)) {
      resolve();
      return;
    }
    const target = Math.min(Math.max(0, t), Math.max(0, (video.duration || 0) - 0.05));
    if (
      video.readyState >= HTMLMediaElement.HAVE_METADATA &&
      Math.abs(video.currentTime - target) < 0.03
    ) {
      resolve();
      return;
    }
    const timer = window.setTimeout(() => {
      cleanup();
      reject(new Error("seek timeout"));
    }, timeoutMs);
    const onSeeked = () => {
      cleanup();
      resolve();
    };
    const onError = () => {
      cleanup();
      reject(new Error("decode error while seeking"));
    };
    const cleanup = () => {
      window.clearTimeout(timer);
      video.removeEventListener("seeked", onSeeked);
      video.removeEventListener("error", onError);
    };
    video.addEventListener("seeked", onSeeked);
    video.addEventListener("error", onError);
    try {
      video.currentTime = target;
    } catch (err) {
      cleanup();
      reject(err instanceof Error ? err : new Error("seek failed"));
    }
  });
}

/**
 * Some WebM files (notably MediaRecorder output written with a timeslice)
 * have no duration header, which a media element reports as Infinity or 0.
 * Seeking far past the end makes Chrome scan the clusters and publish the real
 * duration through `durationchange`. Returns 0 if the duration stays unknown.
 */
async function resolveDuration(video: HTMLVideoElement): Promise<number> {
  if (Number.isFinite(video.duration) && video.duration > 0) return video.duration;

  const hinted = await new Promise<number>((resolve) => {
    let settled = false;
    let timer = 0;
    const finish = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      video.removeEventListener("durationchange", onChange);
      video.removeEventListener("timeupdate", onChange);
      resolve(video.duration);
    };
    const onChange = () => {
      if (Number.isFinite(video.duration) && video.duration > 0) finish();
    };
    timer = window.setTimeout(finish, 4000);
    video.addEventListener("durationchange", onChange);
    video.addEventListener("timeupdate", onChange);
    try {
      video.currentTime = 1e101;
    } catch {
      finish();
    }
  });

  try {
    video.currentTime = 0;
  } catch {
    /* ignore */
  }
  return Number.isFinite(hinted) && hinted > 0 ? hinted : 0;
}

async function captureThumbnail(video: HTMLVideoElement): Promise<string | null> {
  const w = video.videoWidth;
  const h = video.videoHeight;
  if (!w || !h) return null;
  const dur = video.duration || 0;
  const t = dur > 0 ? Math.min(1, dur * 0.12) : 0;
  try {
    await waitSeeked(video, t);
  } catch {
    /* use whatever frame we have */
  }
  const maxW = 360;
  const scale = Math.min(1, maxW / w);
  const cw = Math.max(1, Math.round(w * scale));
  const ch = Math.max(1, Math.round(h * scale));
  const canvas = document.createElement("canvas");
  canvas.width = cw;
  canvas.height = ch;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  try {
    ctx.drawImage(video, 0, 0, cw, ch);
    return canvas.toDataURL("image/jpeg", 0.72);
  } catch {
    return null;
  }
}

export async function probeFile(file: File): Promise<Clip> {
  const objectUrl = URL.createObjectURL(file);
  let video: HTMLVideoElement | null = null;
  try {
    const [creation, loaded] = await Promise.all([
      readEmbeddedCreationTime(file),
      loadVideo(objectUrl),
    ]);
    video = loaded;
    const duration = await resolveDuration(video);
    const thumbnail = await captureThumbnail(video);
    const creationTime = creation ?? file.lastModified;
    return {
      id: crypto.randomUUID(),
      file,
      name: file.name,
      sourcePath: sourcePathOf(file),
      size: file.size,
      lastModified: file.lastModified,
      objectUrl,
      duration,
      width: video.videoWidth || 0,
      height: video.videoHeight || 0,
      creationTime,
      timestampSource: creation != null ? "metadata" : "file-modified",
      thumbnail,
      excluded: false,
      issues: [],
      freezes: [],
      verified: "idle",
    };
  } catch (err) {
    URL.revokeObjectURL(objectUrl);
    throw err instanceof Error ? err : new Error("Failed to read clip");
  } finally {
    if (video) {
      video.removeAttribute("src");
      video.load();
    }
  }
}

export async function mapPool<T, R>(
  items: T[],
  limit: number,
  fn: (item: T, index: number) => Promise<R>,
): Promise<R[]> {
  const results: R[] = new Array(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const i = next++;
      results[i] = await fn(items[i]!, i);
    }
  }
  const n = Math.max(1, Math.min(limit, items.length));
  await Promise.all(Array.from({ length: n }, () => worker()));
  return results;
}

export function sortClips(clips: Clip[]): Clip[] {
  return [...clips].sort((a, b) => {
    if (a.creationTime !== b.creationTime) return a.creationTime - b.creationTime;
    const byName = a.name.localeCompare(b.name);
    if (byName) return byName;
    return a.sourcePath.localeCompare(b.sourcePath);
  });
}
