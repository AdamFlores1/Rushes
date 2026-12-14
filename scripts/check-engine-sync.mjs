import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

/**
 * The Python engine ships twice: once as the source of truth for command-line
 * use, and once in `public/` so the browser app can offer it as a download.
 * The two files must stay byte-identical; edit engine/, then copy.
 */
export const ENGINE_COPIES = ["engine/video_merger.py", "public/video-merger.py"];

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");

export function hashFile(relativePath) {
  return createHash("sha256")
    .update(readFileSync(join(ROOT, relativePath)))
    .digest("hex");
}

export function findEngineDrift() {
  const hashes = ENGINE_COPIES.map((relativePath) => ({
    path: relativePath,
    hash: hashFile(relativePath),
  }));
  const distinct = new Set(hashes.map((entry) => entry.hash));
  return { hashes, inSync: distinct.size === 1 };
}

function runAsScript() {
  const invoked = process.argv[1] ? resolve(process.argv[1]) : "";
  const self = fileURLToPath(import.meta.url);
  const same =
    process.platform === "win32" ? invoked.toLowerCase() === self.toLowerCase() : invoked === self;
  if (!same) return;

  const { hashes, inSync } = findEngineDrift();
  for (const entry of hashes) console.log(`${entry.hash}  ${entry.path}`);
  if (!inSync) {
    console.error(
      "\nEngine copies have drifted. Copy engine/video_merger.py over public/video-merger.py.",
    );
    process.exitCode = 1;
  }
}

runAsScript();
