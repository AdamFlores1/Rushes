import { Loader2, Pause, ScanSearch, Scissors, Square, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { useBinStats, usePlan, useStudio } from "@/lib/store";
import { formatDuration } from "@/lib/video/format";
import { cn } from "@/lib/utils";

export function ActionDock() {
  const job = useStudio((s) => s.job);
  const logs = useStudio((s) => s.logs);
  const runVerify = useStudio((s) => s.runVerify);
  const runFreezeScan = useStudio((s) => s.runFreezeScan);
  const runMerge = useStudio((s) => s.runMerge);
  const cancelJob = useStudio((s) => s.cancelJob);
  const clearAll = useStudio((s) => s.clearAll);
  const stats = useBinStats();
  const parts = usePlan();
  const skip = useStudio((s) => s.settings.skipPreflight);

  const busy = !!job;

  return (
    <div className="border-t border-border bg-surface">
      {job && (
        <div className="px-4 pt-3 sm:px-6">
          <div className="mb-1.5 flex items-center justify-between gap-3 text-xs">
            <span className="truncate text-muted">{job.label}</span>
            <span className="tabular-nums text-subtle">{Math.round(job.progress * 100)}%</span>
          </div>
          <Progress value={job.progress * 100} />
        </div>
      )}

      <div className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-6">
        <p className="text-xs text-muted tabular-nums">
          {stats.active} in cut · {formatDuration(stats.duration)}
          {parts.length ? ` · ${parts.length} part${parts.length === 1 ? "" : "s"}` : ""}
          {stats.excluded ? ` · ${stats.excluded} held` : ""}
          {skip ? " · preflight off" : ""}
        </p>
        <div className="flex flex-wrap gap-2">
          {busy ? (
            <Button variant="secondary" size="sm" onClick={cancelJob}>
              <Square className="size-3.5" />
              Cancel
            </Button>
          ) : null}
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || stats.active === 0}
            onClick={() => void runVerify()}
          >
            {job?.kind === "verify" ? <Loader2 className="animate-spin" /> : <ScanSearch />}
            Verify
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={busy || stats.active === 0}
            onClick={() => void runFreezeScan()}
          >
            {job?.kind === "freezes" ? <Loader2 className="animate-spin" /> : <Pause />}
            Detect stillness
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={busy}
            onClick={() => void clearAll()}
            title="Clear the bin and saved reels"
          >
            <Trash2 />
            Clear all
          </Button>
          <Button size="sm" disabled={busy || parts.length === 0} onClick={() => void runMerge()}>
            {job?.kind === "merge" || job?.kind === "preflight" ? (
              <Loader2 className="animate-spin" />
            ) : (
              <Scissors />
            )}
            Splice reels
          </Button>
        </div>
      </div>

      <LogRail logs={logs} />
    </div>
  );
}

function LogRail({ logs }: { logs: { id: string; level: string; message: string }[] }) {
  if (!logs.length) return null;
  const recent = logs.slice(-8);
  return (
    <div className="max-h-36 overflow-y-auto border-t border-border px-4 py-2 sm:px-6">
      <ul className="space-y-0.5 font-sans text-[11px] leading-relaxed">
        {recent.map((entry) => (
          <li
            key={entry.id}
            className={cn(
              "tabular-nums",
              entry.level === "error" && "text-danger",
              entry.level === "warn" && "text-warn",
              entry.level === "ok" && "text-ok",
              entry.level === "info" && "text-muted",
            )}
          >
            {entry.message}
          </li>
        ))}
      </ul>
    </div>
  );
}
