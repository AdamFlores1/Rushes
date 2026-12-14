import type { Clip, PlannedPart } from "./types";

/**
 * Build parts without crossing maxPartSeconds. A single source clip longer
 * than the cap remains intact in its own part; source clips are never cut.
 */
export function planParts(
  clips: Clip[],
  maxPartSeconds: number,
  startPartNumber = 1,
): PlannedPart[] {
  const parts: PlannedPart[] = [];
  let batch: Clip[] = [];
  let duration = 0;
  let partNumber = startPartNumber;
  const cap =
    Number.isFinite(maxPartSeconds) && maxPartSeconds > 0
      ? maxPartSeconds
      : Number.POSITIVE_INFINITY;

  const flush = () => {
    if (!batch.length) return;
    parts.push({ partNumber, clips: batch, duration });
    partNumber += 1;
    batch = [];
    duration = 0;
  };

  for (const clip of clips) {
    if (clip.excluded) continue;
    if (!Number.isFinite(clip.duration) || clip.duration <= 0) continue;

    // Flush BEFORE adding a clip that would push an existing part over the cap.
    if (batch.length && duration + clip.duration > cap) flush();

    batch.push(clip);
    duration += clip.duration;

    // An over-cap source clip cannot be split, so isolate it immediately.
    if (clip.duration >= cap) flush();
  }
  flush();
  return parts;
}

export function activeClips(clips: Clip[]): Clip[] {
  return clips.filter((c) => !c.excluded && c.duration > 0);
}

export function totalDuration(clips: Clip[]): number {
  return clips.reduce((sum, c) => sum + (c.duration > 0 ? c.duration : 0), 0);
}
