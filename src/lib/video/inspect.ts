import type { FreezeSpan } from "./types";

function attach(url: string, timeoutMs = 15_000): Promise<HTMLVideoElement> {
  return new Promise((resolve, reject) => {
    const video = document.createElement("video");
    video.preload = "auto";
    video.muted = true;
    video.playsInline = true;

    const timer = window.setTimeout(() => {
      cleanup();
      reject(new Error("Timed out while opening video"));
    }, timeoutMs);
    const cleanup = () => {
      window.clearTimeout(timer);
      video.removeEventListener("loadeddata", onReady);
      video.removeEventListener("error", onError);
    };
    const onReady = () => {
      cleanup();
      resolve(video);
    };
    const onError = () => {
      cleanup();
      reject(new Error("Could not decode video"));
    };

    video.addEventListener("loadeddata", onReady);
    video.addEventListener("error", onError);
    video.src = url;
    video.load();
  });
}

function detach(video: HTMLVideoElement) {
  video.pause();
  video.removeAttribute("src");
  video.load();
}

function seek(video: HTMLVideoElement, t: number, timeoutMs = 5000): Promise<number> {
  return new Promise((resolve, reject) => {
    const dur = video.duration || 0;
    const target = Math.min(Math.max(0, t), Math.max(0, dur - 0.04));

    // Setting currentTime to the position we are already at is not guaranteed
    // to emit a seeked event in every browser.
    if (
      video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA &&
      Math.abs(video.currentTime - target) < 0.03
    ) {
      resolve(video.currentTime);
      return;
    }

    const timer = window.setTimeout(() => {
      cleanup();
      reject(new Error("seek timeout"));
    }, timeoutMs);
    const cleanup = () => {
      window.clearTimeout(timer);
      video.removeEventListener("seeked", onSeeked);
      video.removeEventListener("error", onError);
    };
    const onSeeked = () => {
      cleanup();
      resolve(video.currentTime);
    };
    const onError = () => {
      cleanup();
      reject(new Error("decode error while seeking"));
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

function lumaSample(
  video: HTMLVideoElement,
  canvas: HTMLCanvasElement,
  ctx: CanvasRenderingContext2D,
): Float32Array | null {
  const vw = video.videoWidth;
  const vh = video.videoHeight;
  if (!vw || !vh) return null;
  const w = 48;
  const h = Math.max(1, Math.round(48 * (vh / vw)));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  ctx.drawImage(video, 0, 0, w, h);
  const { data } = ctx.getImageData(0, 0, w, h);
  const out = new Float32Array(w * h);
  for (let i = 0, p = 0; i < data.length; i += 4, p++) {
    out[p] = data[i]! * 0.299 + data[i + 1]! * 0.587 + data[i + 2]! * 0.114;
  }
  return out;
}

function meanAbsDiff(a: Float32Array, b: Float32Array): number {
  const n = Math.min(a.length, b.length);
  if (!n) return 0;
  let sum = 0;
  for (let i = 0; i < n; i++) sum += Math.abs(a[i]! - b[i]!);
  return sum / n;
}

/**
 * Browser-safe structural spot check. A web page cannot run the same complete
 * ffmpeg decode pass as the local Python tool, so this deliberately does not
 * claim to verify every frame. It opens the stream and seeks through several
 * positions, including the end, to catch common truncation/decoding failures.
 */
export async function verifyClip(url: string): Promise<string | null> {
  let video: HTMLVideoElement | null = null;
  try {
    video = await attach(url);
    const declared = video.duration;
    if (!video.videoWidth || !video.videoHeight) {
      return "no video stream could be decoded";
    }
    if (!Number.isFinite(declared) || declared <= 0) {
      return "declared duration is missing or invalid";
    }

    const points = [
      0,
      declared * 0.25,
      declared * 0.5,
      declared * 0.75,
      Math.max(0, declared - 0.12),
    ];
    let last = 0;
    for (const t of points) {
      try {
        last = await seek(video, t);
      } catch {
        return `could not decode/seek near ${t.toFixed(1)}s — file may be truncated or unsupported`;
      }
    }

    const gap = declared - last;
    if (gap > Math.max(1.0, declared * 0.02)) {
      return (
        `declared duration ${declared.toFixed(1)}s but the browser could only reach ${last.toFixed(1)}s ` +
        `(gap: ${gap.toFixed(1)}s) — file may be improperly finalized`
      );
    }
    return null;
  } catch (err) {
    return err instanceof Error ? err.message : "verification error";
  } finally {
    if (video) detach(video);
  }
}

/**
 * Detect periods where sampled frames are nearly unchanged. This is only a
 * stillness diagnostic. It cannot distinguish a true application freeze from
 * legitimate inactivity, a paused screen, a still image, or a stationary
 * mouse/UI.
 */
export async function detectFreezes(url: string, minDuration = 5): Promise<FreezeSpan[]> {
  let video: HTMLVideoElement | null = null;
  try {
    video = await attach(url);
    const declared = video.duration || 0;
    if (!Number.isFinite(declared) || declared < minDuration || !video.videoWidth) return [];

    // Coarser sampling substantially reduces random-seek overhead on long clips.
    const interval = declared > 600 ? 2 : declared > 180 ? 1 : 0.5;
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) return [];

    let prev: Float32Array | null = null;
    let staticStart: number | null = null;
    const spans: FreezeSpan[] = [];
    const THRESHOLD = 2.4;

    for (let t = 0; t < declared; t += interval) {
      try {
        await seek(video, t);
      } catch {
        break;
      }
      const sample = lumaSample(video, canvas, ctx);
      if (!sample) continue;
      if (prev) {
        const still = meanAbsDiff(prev, sample) < THRESHOLD;
        if (still && staticStart == null) staticStart = Math.max(0, t - interval);
        if (!still && staticStart != null) {
          const dur = t - staticStart;
          if (dur >= minDuration) spans.push({ start: staticStart, duration: dur });
          staticStart = null;
        }
      }
      prev = sample;
    }
    if (staticStart != null) {
      const dur = declared - staticStart;
      if (dur >= minDuration) spans.push({ start: staticStart, duration: dur });
    }
    return spans;
  } catch {
    return [];
  } finally {
    if (video) detach(video);
  }
}

/** Automatic preflight only returns blocking structural issues. */
export async function preflightScan(url: string): Promise<{ issues: string[] }> {
  const corruption = await verifyClip(url);
  return { issues: corruption ? [corruption] : [] };
}
