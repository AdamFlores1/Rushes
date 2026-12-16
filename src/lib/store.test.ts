import assert from "node:assert/strict";
import { test } from "node:test";
import { useStudio } from "./store";
import { coveredFromManifest, isCovered } from "./video/merge";
import { clipFingerprintMap, type Clip, type Manifest, type MergedReel } from "./video/types";

function clip(name: string, lastModified: number, size = 1000): Clip {
  return {
    id: `${name}-${lastModified}`,
    file: null as unknown as File,
    name,
    sourcePath: name,
    size,
    lastModified,
    objectUrl: "",
    duration: 6,
    width: 320,
    height: 240,
    creationTime: lastModified,
    timestampSource: "file-modified",
    thumbnail: null,
    excluded: false,
    issues: [],
    freezes: [],
    verified: "idle",
  };
}

function manifestOf(clips: Clip[]): Manifest {
  return { parts: { "1": { filename: "merged_part1.webm", clips: clipFingerprintMap(clips) } } };
}

test("clips with the same name from different cards are tracked separately", () => {
  const clips = [clip("GX010001.webm", 1, 1000), clip("GX010001.webm", 2, 2000)];
  const manifest = manifestOf(clips);
  assert.equal(Object.keys(manifest.parts["1"]!.clips).length, 2);
  const covered = coveredFromManifest(manifest);
  assert.ok(clips.every((c) => isCovered(c, covered)));
  assert.ok(!isCovered(clip("GX010001.webm", 3, 3000), covered));
});

test("manifests saved by older versions are still understood", () => {
  const covered = coveredFromManifest({
    parts: {
      "1": { clips: { "a.webm": { size: 1000, lastModified: 1, creationTime: 1 }, "b.webm": 500 } },
    },
  });
  assert.ok(isCovered(clip("a.webm", 1), covered));
  assert.ok(!isCovered(clip("a.webm", 2), covered));
  assert.ok(isCovered(clip("b.webm", 9, 500), covered));
});

test("clearing the bin keeps saved reels and their manifest", () => {
  const clips = [clip("monday.webm", 1)];
  const manifest = manifestOf(clips);
  const reels = [{ filename: "merged_part1.webm" } as MergedReel];
  useStudio.setState({ clips, manifest, reels, job: null });
  useStudio.getState().clearBin();
  assert.deepEqual(useStudio.getState().clips, []);
  assert.equal(useStudio.getState().manifest, manifest);
  assert.equal(useStudio.getState().reels, reels);
});

test("rebuild refuses when clips in saved reels are not loaded", async () => {
  const manifest = manifestOf([clip("monday.webm", 1)]);
  const reels = [{ filename: "merged_part1.webm" } as MergedReel];
  useStudio.setState({
    clips: [clip("older.webm", 0)],
    manifest,
    reels,
    job: null,
    logs: [],
    settings: { ...useStudio.getState().settings, rebuild: true },
  });
  await useStudio.getState().runMerge();
  assert.match(useStudio.getState().logs.at(-1)!.message, /Rebuild stopped.*monday\.webm/);
  assert.equal(useStudio.getState().reels, reels);
  assert.equal(useStudio.getState().manifest, manifest);
});
