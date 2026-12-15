export type SampleSpec = {
  name: string;
  duration: number;
  hue: number;
  lastModified: number;
  freezeAt?: { start: number; duration: number };
  label: string;
};

function pickMime(): string {
  const candidates = ["video/webm;codecs=vp8", "video/webm;codecs=vp9", "video/webm"];
  if (typeof MediaRecorder === "undefined") return "video/webm";
  return candidates.find((c) => MediaRecorder.isTypeSupported(c)) ?? "video/webm";
}

function waitStop(recorder: MediaRecorder): Promise<Blob> {
  return new Promise((resolve, reject) => {
    const chunks: BlobPart[] = [];
    recorder.ondataavailable = (e) => {
      if (e.data.size) chunks.push(e.data);
    };
    recorder.onerror = () => reject(new Error("sample encode failed"));
    recorder.onstop = () => resolve(new Blob(chunks, { type: recorder.mimeType || "video/webm" }));
  });
}

function hsl(h: number, s: number, l: number): string {
  return `hsl(${h} ${s}% ${l}%)`;
}

/**
 * Encode a short synthetic clip so the cutting room is playable without
 * a camera roll. One clip intentionally holds an unchanged image so the optional stillness
 * diagnostic has something to report. Static content is not treated as a failure.
 */
export async function encodeSample(spec: SampleSpec): Promise<File> {
  const w = 640;
  const h = 360;
  const fps = 24;
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("no canvas");

  const stream = canvas.captureStream(fps);
  const mime = pickMime();
  const recorder = new MediaRecorder(stream, { mimeType: mime, videoBitsPerSecond: 1_200_000 });
  const done = waitStop(recorder);
  recorder.start();

  const totalFrames = Math.round(spec.duration * fps);
  const start = performance.now();

  await new Promise<void>((resolve) => {
    let frame = 0;
    const tick = () => {
      const tRaw = frame / fps;
      const frozen =
        spec.freezeAt &&
        tRaw >= spec.freezeAt.start &&
        tRaw < spec.freezeAt.start + spec.freezeAt.duration;
      const tDraw = frozen ? spec.freezeAt!.start : tRaw;

      ctx.fillStyle = hsl(spec.hue, 18, 14);
      ctx.fillRect(0, 0, w, h);

      ctx.fillStyle = hsl(spec.hue, 12, 10);
      ctx.fillRect(0, 0, w, 36);
      ctx.fillRect(0, h - 36, w, 36);

      ctx.fillStyle = hsl(spec.hue, 8, 72);
      ctx.font = "500 13px 'IBM Plex Sans', sans-serif";
      ctx.fillText("RUSHES  ·  CAMERA ROLL", 24, 23);
      ctx.fillText(spec.name, 24, h - 14);

      const barX = 40 + ((tDraw * 90) % (w - 120));
      ctx.fillStyle = hsl(spec.hue, 22, 58);
      ctx.fillRect(barX, h / 2 - 18, 72, 36);

      ctx.fillStyle = hsl(spec.hue, 10, 86);
      ctx.font = "600 42px 'IBM Plex Sans', sans-serif";
      ctx.fillText(spec.label, 24, h / 2 + 10);

      const mm = Math.floor(tDraw / 60);
      const ss = (tDraw % 60).toFixed(2).padStart(5, "0");
      ctx.font = "500 16px 'IBM Plex Sans', sans-serif";
      ctx.fillStyle = frozen ? "hsl(12 55% 62%)" : hsl(spec.hue, 8, 80);
      ctx.fillText(frozen ? `HOLD  ${mm}:${ss}` : `TC  ${mm}:${ss}`, w - 168, 24);

      frame += 1;
      if (frame >= totalFrames) {
        resolve();
        return;
      }
      const target = start + (frame / fps) * 1000;
      const delay = Math.max(0, target - performance.now());
      window.setTimeout(tick, delay);
    };
    tick();
  });

  // Let the encoder drain queued frames before stopping. Without this pause
  // the tail is truncated (and the first encode in a page can come back as a
  // header-only file), so recorded clips end up shorter than their spec.
  await new Promise((resolve) => window.setTimeout(resolve, 250));
  recorder.stop();
  // Wait for the recorder to emit/finish its final chunk before stopping the
  // capture track; stopping first can truncate the last sample's WebM.
  const blob = await done;
  stream.getTracks().forEach((t) => t.stop());
  return new File([blob], spec.name, {
    type: blob.type || "video/webm",
    lastModified: spec.lastModified,
  });
}

export function sampleSpecs(): SampleSpec[] {
  const morning = Date.parse("2026-09-11T09:14:02Z");
  return [
    {
      name: "CAM-A_001.webm",
      duration: 4,
      hue: 210,
      lastModified: morning,
      label: "SLATE A",
    },
    {
      name: "CAM-A_002.webm",
      duration: 3.5,
      hue: 200,
      lastModified: morning + 8_000,
      label: "SLATE A",
    },
    {
      name: "B-ROLL_YARD.webm",
      duration: 5,
      hue: 150,
      lastModified: morning + 8 * 60_000,
      label: "B-ROLL",
    },
    {
      name: "INTERVIEW.webm",
      duration: 9,
      hue: 28,
      lastModified: morning + 52 * 60_000,
      freezeAt: { start: 2, duration: 6 },
      label: "TALKING",
    },
    {
      name: "CUTAWAY.webm",
      duration: 3,
      hue: 8,
      lastModified: morning + 2.5 * 3600_000,
      label: "CUTAWAY",
    },
  ];
}

/**
 * Five simultaneous MediaRecorders starve each other on a busy machine and a
 * clip can come back header-only. Encode in small batches and retry a blob that
 * is too small to contain anything.
 */
const SAMPLE_ENCODE_CONCURRENCY = 2;
const MIN_SAMPLE_BYTES = 4096;

async function encodeWithRetry(spec: SampleSpec): Promise<File> {
  const first = await encodeSample(spec);
  if (first.size >= MIN_SAMPLE_BYTES) return first;
  return encodeSample(spec);
}

async function mapLimited<T, R>(
  items: readonly T[],
  limit: number,
  fn: (item: T) => Promise<R>,
): Promise<R[]> {
  const results = new Array<R>(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    for (;;) {
      const index = next++;
      if (index >= items.length) return;
      results[index] = await fn(items[index]!);
    }
  });
  await Promise.all(workers);
  return results;
}

export async function buildSampleFiles(
  onProgress?: (done: number, total: number, name: string) => void,
): Promise<File[]> {
  const specs = sampleSpecs();
  let done = 0;
  const files = await mapLimited(specs, SAMPLE_ENCODE_CONCURRENCY, async (spec) => {
    const file = await encodeWithRetry(spec);
    done += 1;
    onProgress?.(done, specs.length, spec.name);
    return file;
  });
  onProgress?.(specs.length, specs.length, "done");
  return files;
}
