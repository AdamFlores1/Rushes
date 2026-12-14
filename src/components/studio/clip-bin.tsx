import { EyeOff, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { coveredFromManifest, isCovered } from "@/lib/video/merge";
import { formatDuration, formatStamp } from "@/lib/video/format";
import { useStudio } from "@/lib/store";
import type { Clip } from "@/lib/video/types";

export function ClipBin() {
  const clips = useStudio((s) => s.clips);
  const selectedId = useStudio((s) => s.selectedId);
  const select = useStudio((s) => s.select);
  const toggleExcluded = useStudio((s) => s.toggleExcluded);
  const removeClip = useStudio((s) => s.removeClip);
  const clearBin = useStudio((s) => s.clearBin);
  const manifest = useStudio((s) => s.manifest);
  const rebuild = useStudio((s) => s.settings.rebuild);
  const busy = !!useStudio((s) => s.job);
  const covered = coveredFromManifest(manifest);

  return (
    <section className="flex min-h-0 flex-col border-b border-border lg:h-full lg:border-r lg:border-b-0">
      <div className="flex items-center justify-between px-4 py-3">
        <div>
          <p className="text-[10px] font-medium tracking-[0.22em] text-muted uppercase">Bin</p>
          <p className="text-sm text-fg tabular-nums">
            {clips.length} clip{clips.length === 1 ? "" : "s"}
          </p>
        </div>
        {clips.length > 0 && (
          <Button variant="ghost" size="sm" onClick={clearBin} disabled={busy}>
            Clear
          </Button>
        )}
      </div>
      <ul className="min-h-0 flex-1 space-y-2 overflow-y-auto px-3 pb-4">
        {clips.map((clip) => {
          const already = !rebuild && isCovered(clip, covered);
          return (
            <li key={clip.id}>
              <ClipRow
                clip={clip}
                selected={clip.id === selectedId}
                alreadyMerged={already}
                busy={busy}
                onSelect={() => select(clip.id)}
                onToggle={() => toggleExcluded(clip.id)}
                onRemove={() => removeClip(clip.id)}
              />
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function ClipRow({
  clip,
  selected,
  alreadyMerged,
  busy,
  onSelect,
  onToggle,
  onRemove,
}: {
  clip: Clip;
  selected: boolean;
  alreadyMerged: boolean;
  busy: boolean;
  onSelect: () => void;
  onToggle: () => void;
  onRemove: () => void;
}) {
  const problem = clip.verified === "problem" || clip.issues.length > 0;
  const stillness = clip.freezes.length > 0;
  return (
    <article
      className={cn(
        "group flex gap-3 rounded-[var(--radius-md)] p-2 transition-[box-shadow,background-color] duration-150",
        selected ? "bg-surface-2 shadow-[var(--shadow-border-hover)]" : "hover:bg-surface-2/60",
        clip.excluded && "opacity-45",
      )}
    >
      <button type="button" onClick={onSelect} className="flex min-w-0 flex-1 gap-3 text-left">
        <span className="relative h-14 w-[92px] shrink-0 overflow-hidden rounded-[var(--radius-xs)] bg-surface-2">
          {clip.thumbnail ? (
            <img src={clip.thumbnail} alt="" className="film-thumb h-full w-full object-cover" />
          ) : (
            <span className="absolute inset-0 bg-surface-2" />
          )}
          <span className="absolute right-1 bottom-1 rounded-sm bg-bg/80 px-1 text-[10px] tabular-nums text-fg">
            {formatDuration(clip.duration)}
          </span>
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm text-fg">{clip.name}</span>
          <span className="mt-0.5 block text-xs text-muted tabular-nums">
            {formatStamp(clip.creationTime)}
          </span>
          <span className="mt-1 flex flex-wrap gap-1">
            <Badge tone={clip.timestampSource === "metadata" ? "ok" : "muted"}>
              {clip.timestampSource === "metadata" ? "embedded" : "mtime"}
            </Badge>
            {alreadyMerged && <Badge>merged</Badge>}
            {problem && <Badge tone="warn">issue</Badge>}
            {stillness && <Badge tone="muted">stillness</Badge>}
            {clip.excluded && <Badge>held</Badge>}
          </span>
        </span>
      </button>
      <div className="flex flex-col gap-1">
        <Button
          variant="ghost"
          size="icon-sm"
          className="size-8"
          onClick={onToggle}
          disabled={busy}
          aria-label={clip.excluded ? "Include clip" : "Hold clip out of merge"}
        >
          <EyeOff className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          className="size-8"
          onClick={onRemove}
          disabled={busy}
          aria-label="Remove clip"
        >
          <Trash2 className="size-3.5" />
        </Button>
      </div>
    </article>
  );
}
