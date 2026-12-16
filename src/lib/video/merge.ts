import { even } from "./format";
import { partFilename } from "./own-output";
import { fingerprint } from "./types";
import type { Clip, ManifestClipFingerprint, MergedReel, PlannedPart } from "./types";

function pickMimeType(): string {
  const candidates = [
    "video/webm;codecs=vp9,opus",
    "video/webm;codecs=vp8,opus",
    "video/webm;codecs=vp9",
    "video/webm;codecs=vp8",
    "video/webm",
    "video/mp4;codecs=avc1.42E01F,mp4a.40.2",
    "video/mp4",
  ];
  if (typeof MediaRecorder === "undefined") return "video/webm";
  return candidates.find((c) => MediaRecorder.isTypeSupported(c)) ?? "video/webm";
}

function outputExt(mime: string): string {
  return mime.includes("mp4") ? ".mp4" : ".webm";
}

function waitEvent(target: EventTarget, event: string, timeoutMs = 30_000): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      target.removeEventListener(event, onEvent);
      reject(new Error(`${event} timeout`));
    }, timeoutMs);
    const onEvent = () => {
      window.clearTimeout(timer);
      target.removeEventListener(event, onEvent);
      resolve();
    };
    target.addEventListener(event, onEvent, { once: true });
  });
}

function letterboxDraw(
  ctx: CanvasRenderingContext2D,
  video: HTMLVideoElement,
  canvasW: number,
  canvasH: number,
) {
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, canvasW, canvasH);
  const vw = video.videoWidth || canvasW;
  const vh = video.videoHeight || canvasH;
  const scale = canvasH / vh;
  const dw = vw * scale;
  const dh = canvasH;
  const dx = (canvasW - dw) / 2;
  ctx.drawImage(video, dx, 0, dw, dh);
}

export type MergeProgress = {
  partNumber: number;
  clipName: string;
  clipIndex: number;
  clipCount: number;
  fraction: number;
};

/**
 * Concatenate a planned part by playing each clip into a canvas and encoding
 * with MediaRecorder. Clips are scaled to targetHeight (aspect preserved) and
 * composed onto a shared canvas — moviepy's compose method, in the browser.
 */
export async function mergePart(
  part: PlannedPart,
  options: {
    targetHeight: number;
    outputBase: string;
    signal?: AbortSignal;
    onProgress?: (p: MergeProgress) => void;
    /** Fired when splicing pauses because the tab was hidden, and when it resumes. */
    onHiddenChange?: (hidden: boolean) => void;
  },
): Promise<MergedReel> {
  const clips = part.clips.filter((c) => c.duration > 0);
  if (!clips.length) throw new Error("Part has no playable clips");

  const mime = pickMimeType();
  const ext = outputExt(mime);
  const filename = partFilename(options.outputBase, part.partNumber, ext);

  let maxW = 0;
  for (const c of clips) {
    if (!c.width || !c.height) continue;
    maxW = Math.max(maxW, (c.width / c.height) * options.targetHeight);
  }
  const canvasH = even(options.targetHeight);
  const canvasW = even(Math.max(maxW || (canvasH * 16) / 9, 2));

  const canvas = document.createElement("canvas");
  canvas.width = canvasW;
  canvas.height = canvasH;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Could not create canvas context");
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, canvasW, canvasH);

  const canvasStream = canvas.captureStream(30);
  const videoTrack = canvasStream.getVideoTracks()[0];
  if (!videoTrack) throw new Error("Could not capture canvas stream");

  const audioCtx = new AudioContext();
  const dest = audioCtx.createMediaStreamDestination();
  await audioCtx.resume();

  const mixed = new MediaStream([videoTrack, ...dest.stream.getAudioTracks()]);
  const bits = options.targetHeight >= 1080 ? 8_000_000 : 4_500_000;
  const recorder = new MediaRecorder(mixed, {
    mimeType: mime,
    videoBitsPerSecond: bits,
  });

  const chunks: BlobPart[] = [];
  recorder.ondataavailable = (e) => {
    if (e.data.size > 0) chunks.push(e.data);
  };

  const video = document.createElement("video");
  video.playsInline = true;
  video.crossOrigin = "anonymous";
  video.muted = false;
  video.volume = 1;
  video.preload = "auto";

  let sourceNode: MediaElementAudioSourceNode | null = null;
  const ensureAudio = () => {
    if (sourceNode) return;
    try {
      sourceNode = audioCtx.createMediaElementSource(video);
      sourceNode.connect(dest);
    } catch {
      /* already connected or no audio graph */
    }
  };

  // Browsers stop delivering video frames to hidden pages, so recording on
  // would bake a frozen picture into the reel. Pause everything until the tab
  // is visible again.
  let playing = false;
  const onVisibilityChange = () => {
    options.onHiddenChange?.(document.hidden);
    if (document.hidden) {
      if (recorder.state === "recording") recorder.pause();
      if (playing) video.pause();
    } else {
      if (recorder.state === "paused") recorder.resume();
      if (playing && !video.ended) void video.play().catch(() => undefined);
    }
  };
  const waitUntilVisible = () =>
    new Promise<void>((resolve, reject) => {
      const cleanup = () => {
        document.removeEventListener("visibilitychange", check);
        options.signal?.removeEventListener("abort", onAbort);
      };
      const check = () => {
        if (document.hidden) return;
        cleanup();
        resolve();
      };
      const onAbort = () => {
        cleanup();
        reject(new DOMException("Aborted", "AbortError"));
      };
      if (options.signal?.aborted) return onAbort();
      if (!document.hidden) return resolve();
      document.addEventListener("visibilitychange", check);
      options.signal?.addEventListener("abort", onAbort);
    });

  const stopAll = async () => {
    document.removeEventListener("visibilitychange", onVisibilityChange);
    if (recorder.state !== "inactive") {
      const stopped = waitEvent(recorder, "stop", 10_000);
      recorder.stop();
      await stopped.catch(() => undefined);
    }
    video.pause();
    video.removeAttribute("src");
    video.load();
    videoTrack.stop();
    dest.stream.getTracks().forEach((t) => t.stop());
    await audioCtx.close().catch(() => undefined);
  };

  if (options.signal?.aborted) {
    await audioCtx.close().catch(() => undefined);
    throw new DOMException("Aborted", "AbortError");
  }

  // No timeslice: Chrome finalizes a single-shot recording with a WebM
  // duration header. `start(250)` yields chunks whose combined file has no
  // duration (Infinity in media elements, unseekable in many players).
  document.addEventListener("visibilitychange", onVisibilityChange);

  try {
    await waitUntilVisible();
    recorder.start();

    for (let i = 0; i < clips.length; i++) {
      if (options.signal?.aborted) throw new DOMException("Aborted", "AbortError");
      const clip = clips[i]!;
      options.onProgress?.({
        partNumber: part.partNumber,
        clipName: clip.name,
        clipIndex: i,
        clipCount: clips.length,
        fraction: 0,
      });

      await waitUntilVisible();
      video.src = clip.objectUrl;
      await waitEvent(video, "loadeddata", 20_000);
      ensureAudio();

      const draw = () => {
        letterboxDraw(ctx, video, canvasW, canvasH);
      };

      let raf = 0;
      let videoFrameCallback = 0;
      let stoppedDrawing = false;
      let lastProgressAt = 0;
      const reportProgress = (now: number) => {
        if (now - lastProgressAt < 250) return;
        lastProgressAt = now;
        options.onProgress?.({
          partNumber: part.partNumber,
          clipName: clip.name,
          clipIndex: i,
          clipCount: clips.length,
          fraction: clip.duration > 0 ? Math.min(1, video.currentTime / clip.duration) : 0,
        });
      };
      const fallbackLoop = (now: number) => {
        if (stoppedDrawing) return;
        draw();
        reportProgress(now);
        raf = requestAnimationFrame(fallbackLoop);
      };
      const frameLoop: VideoFrameRequestCallback = (now) => {
        if (stoppedDrawing) return;
        draw();
        reportProgress(now);
        videoFrameCallback = video.requestVideoFrameCallback(frameLoop);
      };
      if ("requestVideoFrameCallback" in video) {
        videoFrameCallback = video.requestVideoFrameCallback(frameLoop);
      } else {
        raf = requestAnimationFrame(fallbackLoop);
      }

      try {
        await waitUntilVisible();
        playing = true;
        // Listen for the end before play(): hiding the tab can interrupt play().
        const finished = new Promise<void>((resolve, reject) => {
          const onEnded = () => {
            cleanup();
            resolve();
          };
          const onAbort = () => {
            cleanup();
            reject(new DOMException("Aborted", "AbortError"));
          };
          const onError = () => {
            cleanup();
            reject(new Error(`Playback failed for ${clip.name}`));
          };
          const cleanup = () => {
            video.removeEventListener("ended", onEnded);
            video.removeEventListener("error", onError);
            options.signal?.removeEventListener("abort", onAbort);
          };
          video.addEventListener("ended", onEnded);
          video.addEventListener("error", onError);
          options.signal?.addEventListener("abort", onAbort, { once: true });
        });
        finished.catch(() => undefined);
        await video.play().catch((err: unknown) => {
          if (!(err instanceof DOMException && err.name === "AbortError")) throw err;
        });
        await finished;
      } finally {
        playing = false;
        stoppedDrawing = true;
        if (raf) cancelAnimationFrame(raf);
        if (videoFrameCallback && "cancelVideoFrameCallback" in video) {
          video.cancelVideoFrameCallback(videoFrameCallback);
        }
        draw();
        video.pause();
      }
    }

    await waitUntilVisible();
    if (recorder.state !== "inactive") {
      // Drain the encoder's queued final frames; stopping immediately after
      // the last draw can drop the tail of the last clip.
      await new Promise((resolve) => window.setTimeout(resolve, 200));
      const stopped = waitEvent(recorder, "stop", 15_000);
      recorder.stop();
      await stopped;
    }
  } catch (err) {
    await stopAll();
    throw err;
  }

  document.removeEventListener("visibilitychange", onVisibilityChange);
  video.removeAttribute("src");
  video.load();
  videoTrack.stop();
  dest.stream.getTracks().forEach((t) => t.stop());
  await audioCtx.close().catch(() => undefined);

  const blob = new Blob(chunks, { type: mime.split(";")[0] });
  const url = URL.createObjectURL(blob);
  return {
    partNumber: part.partNumber,
    filename,
    blob,
    url,
    duration: part.duration,
    clipNames: clips.map((c) => c.name),
  };
}

export function coveredFromManifest(manifest: {
  parts: Record<string, { clips: Record<string, ManifestClipFingerprint | number> }>;
}): Map<string, ManifestClipFingerprint | number> {
  const covered = new Map<string, ManifestClipFingerprint | number>();
  for (const entry of Object.values(manifest.parts)) {
    for (const [key, value] of Object.entries(entry.clips)) {
      if (typeof value === "number" || key.endsWith(`::${value.size}::${value.lastModified}`)) {
        covered.set(key, value);
      } else {
        // Manifests saved by older versions were keyed by source path alone.
        covered.set(fingerprint({ name: key, ...value }), value);
      }
    }
  }
  return covered;
}

export function isCovered(
  clip: Pick<Clip, "name" | "sourcePath" | "size" | "lastModified">,
  covered: Map<string, ManifestClipFingerprint | number>,
): boolean {
  if (covered.has(fingerprint(clip)) || covered.has(fingerprint({ ...clip, sourcePath: "" }))) {
    return true;
  }
  const legacy = covered.get(clip.sourcePath) ?? covered.get(clip.name);
  return typeof legacy === "number" && legacy === clip.size; // v1 manifest compatibility
}
