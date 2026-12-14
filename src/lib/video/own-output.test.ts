import assert from "node:assert/strict";
import { test } from "node:test";
import { isOwnOutput, partFilename } from "./own-output.ts";

test("numbered parts of the configured output count as own output", () => {
  assert.equal(isOwnOutput("merged_part1.webm", "merged.webm"), true);
  assert.equal(isOwnOutput("merged_part12.webm", "merged.webm"), true);
});

test("the requested output name itself counts as own output", () => {
  assert.equal(isOwnOutput("merged.webm", "merged.webm"), true);
  assert.equal(isOwnOutput("MERGED.WEBM", "merged.webm"), true);
});

test("parts are recognised whatever video container the browser picked", () => {
  assert.equal(isOwnOutput("merged_part1.mp4", "merged.webm"), true);
  assert.equal(isOwnOutput("merged_part1.mkv", "merged.webm"), true);
});

test("unrelated files are not mistaken for own output", () => {
  assert.equal(isOwnOutput("CAM_001.mp4", "merged.webm"), false);
  assert.equal(isOwnOutput("other_part1.webm", "merged.webm"), false);
  assert.equal(isOwnOutput("merged_part1.txt", "merged.webm"), false);
  assert.equal(isOwnOutput("merged_partx.webm", "merged.webm"), false);
  assert.equal(isOwnOutput("merged.webm.bak", "merged.webm"), false);
});

test("paths are compared on the file name only", () => {
  assert.equal(isOwnOutput("C:\\footage\\merged_part2.webm", "merged.webm"), true);
  assert.equal(isOwnOutput("/media/card/merged_part2.webm", "merged.webm"), true);
});

test("part filenames derive from a sane stem", () => {
  assert.equal(partFilename("merged.webm", 3, ".webm"), "merged_part3.webm");
  assert.equal(partFilename("C:\\out\\day-01.mp4", 1, ".mp4"), "day-01_part1.mp4");
  assert.equal(partFilename(".webm", 2, ".webm"), "merged_part2.webm");
});
