import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { ENGINE_COPIES, findEngineDrift, hashFile } from "./check-engine-sync.mjs";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

function readEngine(relativePath) {
  return readFileSync(join(ROOT, relativePath), "utf8");
}

test("both engine copies are present and hashable", () => {
  assert.deepEqual(ENGINE_COPIES, ["engine/video_merger.py", "public/video-merger.py"]);
  for (const relativePath of ENGINE_COPIES) {
    assert.match(hashFile(relativePath), /^[0-9a-f]{64}$/);
  }
});

test("engine copies are byte-identical", () => {
  const { hashes, inSync } = findEngineDrift();
  const report = hashes.map((entry) => `${entry.hash}  ${entry.path}`).join("\n");
  assert.equal(inSync, true, `drifted copies:\n${report}`);
});

test("engine source stays pure ASCII so Windows consoles can print it", () => {
  const source = readEngine("engine/video_merger.py");
  for (const [index, line] of source.split(/\r?\n/).entries()) {
    assert.match(line, /^[\x20-\x7e]*$/, `non-ASCII character on line ${index + 1}`);
  }
});

test("engine documents its FFmpeg and MoviePy requirements", () => {
  const source = readEngine("engine/video_merger.py");
  assert.match(source, /ffmpeg/i);
  assert.match(source, /moviepy/i);
});
