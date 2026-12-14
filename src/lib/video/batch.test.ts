import assert from "node:assert/strict";
import { test } from "node:test";
import { activeClips, planParts, totalDuration } from "./batch.ts";
import type { Clip } from "./types.ts";

let sequence = 0;

function clip(duration: number, overrides: Partial<Clip> = {}): Clip {
  sequence += 1;
  return {
    id: `clip-${sequence}`,
    file: null as unknown as File,
    name: `clip-${sequence}.mp4`,
    sourcePath: `clip-${sequence}.mp4`,
    size: 0,
    lastModified: 0,
    objectUrl: "",
    duration,
    width: 1920,
    height: 1080,
    creationTime: 0,
    timestampSource: "file-modified",
    thumbnail: null,
    excluded: false,
    issues: [],
    freezes: [],
    verified: "idle",
    ...overrides,
  };
}

function durations(clips: Clip[]): number[] {
  return clips.map((item) => item.duration);
}

test("packs clips up to the cap and starts a new part when a clip would overflow", () => {
  const parts = planParts([clip(4), clip(4), clip(4)], 10);
  assert.equal(parts.length, 2);
  assert.deepEqual(durations(parts[0]!.clips), [4, 4]);
  assert.equal(parts[0]!.duration, 8);
  assert.deepEqual(durations(parts[1]!.clips), [4]);
  assert.equal(parts[1]!.duration, 4);
});

test("fills a part exactly to the cap without splitting", () => {
  const parts = planParts([clip(5), clip(5)], 10);
  assert.equal(parts.length, 1);
  assert.equal(parts[0]!.duration, 10);
});

test("keeps a clip longer than the cap intact in its own part", () => {
  const long = clip(45);
  const parts = planParts([clip(5), long, clip(5)], 30);
  assert.equal(parts.length, 3);
  assert.deepEqual(durations(parts[1]!.clips), [45]);
  assert.equal(parts[1]!.duration, 45);
  // The over-cap clip is flushed immediately, so the next clip cannot join it.
  assert.deepEqual(durations(parts[2]!.clips), [5]);
});

test("skips excluded clips and clips with no usable duration", () => {
  const parts = planParts(
    [clip(3), clip(8, { excluded: true }), clip(0), clip(Number.NaN), clip(3)],
    10,
  );
  assert.equal(parts.length, 1);
  assert.deepEqual(durations(parts[0]!.clips), [3, 3]);
});

test("an unusable cap collapses to a single part", () => {
  for (const cap of [0, -5, Number.NaN, Number.POSITIVE_INFINITY]) {
    const parts = planParts([clip(3), clip(3)], cap);
    assert.equal(parts.length, 1, `cap ${cap}`);
    assert.equal(parts[0]!.clips.length, 2);
  }
});

test("continues numbering from the requested part", () => {
  const parts = planParts([clip(4), clip(4)], 5, 7);
  assert.deepEqual(
    parts.map((part) => part.partNumber),
    [7, 8],
  );
});

test("an empty bin plans no parts", () => {
  assert.deepEqual(planParts([], 10), []);
});

test("activeClips drops excluded and zero-length clips", () => {
  const kept = activeClips([clip(2), clip(2, { excluded: true }), clip(0)]);
  assert.equal(kept.length, 1);
});

test("totalDuration ignores zero and negative lengths", () => {
  assert.equal(totalDuration([clip(2), clip(0), clip(-3), clip(2.5)]), 4.5);
});
