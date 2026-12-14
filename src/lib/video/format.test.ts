import assert from "node:assert/strict";
import { test } from "node:test";
import {
  baseName,
  even,
  extensionOf,
  formatBytes,
  formatClock,
  formatDuration,
  formatStamp,
  pad2,
} from "./format.ts";

test("formatDuration renders minutes and hours", () => {
  assert.equal(formatDuration(0), "0:00");
  assert.equal(formatDuration(9.4), "0:09");
  assert.equal(formatDuration(65), "1:05");
  assert.equal(formatDuration(600), "10:00");
  assert.equal(formatDuration(3661), "1:01:01");
});

test("formatDuration refuses unusable numbers", () => {
  assert.equal(formatDuration(Number.NaN), "—");
  assert.equal(formatDuration(Number.POSITIVE_INFINITY), "—");
  assert.equal(formatDuration(-1), "—");
});

test("formatClock uses the mSSs form used in the part rail", () => {
  assert.equal(formatClock(0), "0m00s");
  assert.equal(formatClock(75.9), "1m15s");
  assert.equal(formatClock(Number.NaN), "0:00");
});

test("formatBytes scales through B, KB, MB and GB", () => {
  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(formatBytes(20 * 1024), "20 KB");
  assert.equal(formatBytes(5 * 1024 * 1024), "5.0 MB");
  assert.equal(formatBytes(2 * 1024 * 1024 * 1024), "2.00 GB");
  assert.equal(formatBytes(-1), "—");
});

test("formatStamp shows a short local date and clock time", () => {
  const stamp = formatStamp(new Date(2024, 4, 1, 9, 5, 7).getTime());
  assert.equal(stamp, "May 1 09:05:07");
  assert.equal(formatStamp(Number.NaN), "unknown");
});

test("even rounds to the nearest even integer for encoder dimensions", () => {
  assert.equal(even(1279.6), 1280);
  assert.equal(even(1080), 1080);
  assert.equal(even(1081), 1082);
  assert.equal(even(2.2), 2);
});

test("extension and base name helpers keep dotted names intact", () => {
  assert.equal(extensionOf("CAM_001.MP4"), ".mp4");
  assert.equal(baseName("CAM_001.MP4"), "CAM_001");
  assert.equal(baseName("take.2.final.mov"), "take.2.final");
  assert.equal(extensionOf("noextension"), "");
  assert.equal(baseName("noextension"), "noextension");
});

test("pad2 pads single digits", () => {
  assert.equal(pad2(7), "07");
  assert.equal(pad2(12), "12");
});
