import { useStudio, usePlan } from "@/lib/store";
import { formatDuration } from "@/lib/video/format";
import { cn } from "@/lib/utils";
import type { PlannedPart } from "@/lib/video/types";

export function ReelPlan() {
  const parts = usePlan();
  const maxPart = useStudio((s) => s.settings.maxPartSeconds);
  const select = useStudio((s) => s.select);
  const selectedId = useStudio((s) => s.selectedId);
  const reels = useStudio((s) => s.reels);
  const downloadReel = useStudio((s) => s.downloadReel);

  if (!parts.length && !reels.length) {
    return (
      <section className="flex min-h-[220px] flex-col justify-center px-6 py-10">
        <p className="text-[10px] font-medium tracking-[0.22em] text-muted uppercase">Reel plan</p>
        <p className="mt-2 max-w-sm text-sm text-muted">
          Clips will land here in chronological order, grouped into parts at the cap you set. This
          is the dry run — nothing is encoded until you splice.
        </p>
      </section>
    );
  }

  return (
    <section className="flex min-h-0 flex-col lg:h-full">
      <div className="flex items-end justify-between px-4 py-3 sm:px-6">
        <div>
          <p className="text-[10px] font-medium tracking-[0.22em] text-muted uppercase">
            {parts.length ? "Reel plan" : "Output"}
          </p>
          <p className="text-sm text-fg tabular-nums">
            {parts.length
              ? `${parts.length} part${parts.length === 1 ? "" : "s"} · cap ${formatDuration(maxPart)}`
              : `${reels.length} reel${reels.length === 1 ? "" : "s"} ready`}
          </p>
        </div>
      </div>
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 pb-6 sm:px-6">
        {reels.length > 0 && (
          <div className="space-y-2">
            <p className="text-[10px] font-medium tracking-[0.18em] text-muted uppercase">Output</p>
            {reels.map((reel) => (
              <button
                key={reel.url}
                type="button"
                onClick={() => downloadReel(reel)}
                className="flex w-full items-center justify-between rounded-[var(--radius-md)] bg-surface-2 px-3 py-2.5 text-left shadow-[var(--shadow-border)]"
              >
                <span>
                  <span className="block text-sm text-fg">{reel.filename}</span>
                  <span className="text-xs text-muted tabular-nums">
                    {formatDuration(reel.duration)} · {reel.clipNames.length} clip
                    {reel.clipNames.length === 1 ? "" : "s"} · download
                  </span>
                </span>
              </button>
            ))}
          </div>
        )}
        {parts.map((part) => (
          <PartStrip
            key={part.partNumber}
            part={part}
            maxPart={maxPart}
            selectedId={selectedId}
            onSelect={select}
          />
        ))}
      </div>
    </section>
  );
}

function PartStrip({
  part,
  maxPart,
  selectedId,
  onSelect,
}: {
  part: PlannedPart;
  maxPart: number;
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const fill = Math.min(100, (part.duration / maxPart) * 100);
  return (
    <article>
      <div className="mb-2 flex items-baseline justify-between gap-3">
        <h3 className="text-sm font-medium text-fg">
          Part {part.partNumber}
          <span className="ml-2 text-xs font-normal text-muted tabular-nums">
            {formatDuration(part.duration)} · {part.clips.length} clip
            {part.clips.length === 1 ? "" : "s"}
          </span>
        </h3>
        <span className="text-[11px] text-subtle tabular-nums">{Math.round(fill)}% of cap</span>
      </div>
      <div className="overflow-hidden rounded-[var(--radius-lg)] bg-surface-2 shadow-[var(--shadow-border)]">
        <div className="sprocket-rail h-2.5" />
        <div className="flex gap-1 overflow-x-auto p-2">
          {part.clips.map((clip) => (
            <button
              key={clip.id}
              type="button"
              onClick={() => onSelect(clip.id)}
              className={cn(
                "w-[108px] shrink-0 overflow-hidden rounded-[var(--radius-xs)] text-left transition-opacity duration-150",
                selectedId === clip.id ? "opacity-100" : "opacity-80 hover:opacity-100",
              )}
            >
              <span className="block aspect-video bg-bg">
                {clip.thumbnail && (
                  <img
                    src={clip.thumbnail}
                    alt=""
                    className="film-thumb h-full w-full object-cover"
                  />
                )}
              </span>
              <span className="mt-1 block truncate px-0.5 text-[11px] text-fg">{clip.name}</span>
              <span className="block px-0.5 text-[10px] text-muted tabular-nums">
                {formatDuration(clip.duration)}
              </span>
            </button>
          ))}
        </div>
        <div className="px-2 pb-2">
          <div className="h-1 overflow-hidden rounded-full bg-bg">
            <div className="h-full bg-accent" style={{ width: `${fill}%` }} />
          </div>
        </div>
        <div className="sprocket-rail h-2.5" />
      </div>
    </article>
  );
}
