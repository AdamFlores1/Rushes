import { useEffect, useRef } from "react";
import { Badge } from "@/components/ui/badge";
import { formatBytes, formatDuration, formatStamp } from "@/lib/video/format";
import { useStudio } from "@/lib/store";

export function Inspector() {
  const clips = useStudio((s) => s.clips);
  const selectedId = useStudio((s) => s.selectedId);
  const clip = clips.find((c) => c.id === selectedId) ?? clips[0] ?? null;
  const videoRef = useRef<HTMLVideoElement>(null);

  const objectUrl = clip?.objectUrl ?? null;
  useEffect(() => {
    const el = videoRef.current;
    if (!el || !objectUrl) return;
    el.pause();
    el.src = objectUrl;
    el.load();
  }, [objectUrl]);

  if (!clip) {
    return (
      <aside className="flex min-h-0 flex-col border-t border-border xl:border-t-0 xl:border-l">
        <div className="px-4 py-3">
          <p className="text-[10px] font-medium tracking-[0.22em] text-muted uppercase">
            Inspector
          </p>
          <p className="mt-2 text-sm text-muted">Select a clip to inspect.</p>
        </div>
      </aside>
    );
  }

  return (
    <aside className="flex min-h-0 flex-col border-t border-border xl:border-t-0 xl:border-l">
      <div className="px-4 py-3">
        <p className="text-[10px] font-medium tracking-[0.22em] text-muted uppercase">Inspector</p>
        <h2 className="mt-1 truncate text-sm font-medium text-fg">{clip.name}</h2>
      </div>
      <div className="px-4">
        <video
          ref={videoRef}
          className="film-thumb aspect-video w-full rounded-[var(--radius-md)] bg-bg"
          controls
          playsInline
          preload="metadata"
        />
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-3 px-4 py-4 text-sm">
        <Meta label="Recorded" value={formatStamp(clip.creationTime)} />
        <Meta
          label="Timestamp"
          value={clip.timestampSource === "metadata" ? "Embedded" : "File modified"}
        />
        <Meta label="Duration" value={formatDuration(clip.duration)} />
        <Meta
          label="Frame"
          value={clip.width && clip.height ? `${clip.width}×${clip.height}` : "—"}
        />
        <Meta label="Size" value={formatBytes(clip.size)} />
        <Meta
          label="Verify"
          value={
            clip.verified === "clean"
              ? "Clean"
              : clip.verified === "problem"
                ? "Problem"
                : "Not run"
          }
        />
      </dl>
      {(clip.issues.length > 0 || clip.freezes.length > 0) && (
        <div className="space-y-2 px-4 pb-4">
          {clip.issues.map((issue) => (
            <p key={issue} className="text-xs leading-relaxed text-warn">
              {issue}
            </p>
          ))}
          {clip.freezes.map((f) => (
            <Badge key={`${f.start}-${f.duration}`} tone="warn">
              Still picture {formatDuration(f.duration)} @ {formatDuration(f.start)}
            </Badge>
          ))}
        </div>
      )}
    </aside>
  );
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-[11px] text-subtle">{label}</dt>
      <dd className="mt-0.5 text-fg tabular-nums">{value}</dd>
    </div>
  );
}
