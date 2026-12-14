import { baseName, extensionOf } from "./format";
import { VIDEO_EXTENSIONS } from "./types";

/**
 * True if `filename` looks like a file this studio would itself produce for
 * the given output target. The actual browser encoder may choose WebM even if
 * the user typed an MP4-ish name, so numbered parts are matched against any
 * supported video extension rather than only the requested one.
 */
export function isOwnOutput(filename: string, outputName: string): boolean {
  const name = (filename.split(/[/\\]/).pop() ?? filename).toLowerCase();
  const outputBase = (outputName.split(/[/\\]/).pop() ?? outputName).toLowerCase();
  if (name === outputBase) return true;

  const stem = baseName(outputBase);
  const prefix = `${stem}_part`;
  if (!name.startsWith(prefix)) return false;

  const ext = extensionOf(name);
  if (!VIDEO_EXTENSIONS.includes(ext as (typeof VIDEO_EXTENSIONS)[number])) return false;
  const middle = name.slice(prefix.length, name.length - ext.length);
  return /^\d+$/.test(middle);
}

export function partFilename(outputBase: string, partNumber: number, ext: string): string {
  const stem = baseName(outputBase.split(/[/\\]/).pop() ?? outputBase) || "merged";
  return `${stem}_part${partNumber}${ext}`;
}
