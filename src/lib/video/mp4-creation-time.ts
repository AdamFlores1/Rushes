const MAC_EPOCH_OFFSET = 2082844800;

function readU32(view: DataView, offset: number): number {
  return view.getUint32(offset);
}

function readU64(view: DataView, offset: number): number {
  const hi = view.getUint32(offset);
  const lo = view.getUint32(offset + 4);
  return hi * 2 ** 32 + lo;
}

function boxType(view: DataView, offset: number): string {
  return String.fromCharCode(
    view.getUint8(offset),
    view.getUint8(offset + 1),
    view.getUint8(offset + 2),
    view.getUint8(offset + 3),
  );
}

function macToUnixMs(macSeconds: number): number | null {
  if (!Number.isFinite(macSeconds) || macSeconds <= 0) return null;
  const unix = macSeconds - MAC_EPOCH_OFFSET;
  if (unix <= 0 || unix > 4_000_000_000) return null;
  return unix * 1000;
}

function walkBoxes(
  view: DataView,
  start: number,
  end: number,
  onBox: (type: string, contentStart: number, contentEnd: number) => boolean | void,
): boolean {
  let offset = start;
  while (offset + 8 <= end) {
    let size = readU32(view, offset);
    const type = boxType(view, offset + 4);
    let header = 8;
    if (size === 1) {
      if (offset + 16 > end) break;
      size = readU64(view, offset + 8);
      header = 16;
    } else if (size === 0) {
      size = end - offset;
    }
    if (size < header || offset + size > end) break;
    const contentStart = offset + header;
    const contentEnd = offset + size;
    const stop = onBox(type, contentStart, contentEnd);
    if (stop) return true;
    offset += size;
  }
  return false;
}

function parseMvhd(view: DataView, start: number, end: number): number | null {
  if (end - start < 8) return null;
  const version = view.getUint8(start);
  try {
    if (version === 1) {
      if (end - start < 20) return null;
      return macToUnixMs(readU64(view, start + 4));
    }
    if (end - start < 12) return null;
    return macToUnixMs(readU32(view, start + 4));
  } catch {
    return null;
  }
}

function findMvhd(view: DataView, start: number, end: number): number | null {
  let found: number | null = null;
  walkBoxes(view, start, end, (type, cs, ce) => {
    if (type === "mvhd") {
      found = parseMvhd(view, cs, ce);
      return true;
    }
    if (type === "moov" || type === "trak" || type === "mdia" || type === "minf") {
      found = findMvhd(view, cs, ce);
      return found != null;
    }
    return false;
  });
  return found;
}

const ISO_DATE_RE = /\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?/;

function parseQuickTimeDate(buffer: ArrayBuffer): number | null {
  const text = new TextDecoder("latin1").decode(buffer);
  const keyIdx = text.indexOf("com.apple.quicktime.creationdate");
  if (keyIdx < 0) return null;
  const window = text.slice(keyIdx, keyIdx + 240);
  const match = window.match(ISO_DATE_RE);
  if (!match) return null;
  let raw = match[0];
  if (/[+-]\d{4}$/.test(raw)) {
    raw = `${raw.slice(0, -2)}:${raw.slice(-2)}`;
  }
  const ms = Date.parse(raw);
  return Number.isNaN(ms) ? null : ms;
}

/**
 * Locate an mvhd atom inside a byte slice even when that slice begins in the
 * middle of some earlier MP4 atom. This matters for tail reads: file.slice()
 * almost never starts exactly at a box boundary, so a normal top-level box
 * walk can stop before it ever reaches a moov/mvhd near EOF.
 */
function findMvhdAnywhere(view: DataView): number | null {
  const end = view.byteLength;
  for (let typeOffset = 4; typeOffset + 4 <= end; typeOffset++) {
    if (boxType(view, typeOffset) !== "mvhd") continue;
    const boxStart = typeOffset - 4;
    let size = readU32(view, boxStart);
    let header = 8;
    if (size === 1) {
      if (boxStart + 16 > end) continue;
      size = readU64(view, boxStart + 8);
      header = 16;
    } else if (size === 0) {
      size = end - boxStart;
    }
    if (size < header || boxStart + size > end) continue;
    const parsed = parseMvhd(view, boxStart + header, boxStart + size);
    if (parsed != null) return parsed;
  }
  return null;
}

async function sliceBuffer(file: File, start: number, length: number): Promise<ArrayBuffer> {
  const end = Math.min(file.size, start + length);
  const blob = file.slice(start, end);
  return blob.arrayBuffer();
}

/**
 * Read an embedded recording timestamp from MP4/MOV (mvhd creation_time or
 * QuickTime creationdate). Returns epoch ms, or null if absent/unreadable.
 */
export async function readEmbeddedCreationTime(file: File): Promise<number | null> {
  const name = file.name.toLowerCase();
  const likely =
    name.endsWith(".mp4") ||
    name.endsWith(".mov") ||
    name.endsWith(".m4v") ||
    file.type.includes("mp4") ||
    file.type.includes("quicktime");
  if (!likely && file.size > 0) {
    // Avoid reading up to 16 MB from every WebM/MKV/AVI just to discover that
    // it is not an ISO-BMFF/QuickTime file. Still allow oddly named MP4 files
    // when their normal ftyp signature is present near the start.
    try {
      const signature = await sliceBuffer(file, 0, 32);
      if (signature.byteLength < 12 || boxType(new DataView(signature), 4) !== "ftyp") {
        return null;
      }
    } catch {
      return null;
    }
  }

  const WINDOW = 8 * 1024 * 1024;
  const HEAD = Math.min(file.size, WINDOW);
  const TAIL = Math.min(file.size, WINDOW);

  try {
    const head = await sliceBuffer(file, 0, HEAD);
    const qtHead = parseQuickTimeDate(head);
    if (qtHead) return qtHead;
    const headView = new DataView(head);
    const fromHead = findMvhd(headView, 0, head.byteLength) ?? findMvhdAnywhere(headView);
    if (fromHead) return fromHead;

    if (file.size > HEAD) {
      const tailStart = Math.max(0, file.size - TAIL);
      const tail = await sliceBuffer(file, tailStart, TAIL);
      const qtTail = parseQuickTimeDate(tail);
      if (qtTail) return qtTail;
      const tailView = new DataView(tail);
      const fromTail = findMvhdAnywhere(tailView);
      if (fromTail) return fromTail;
    }
  } catch {
    return null;
  }
  return null;
}
