import { useCallback, useEffect, useRef, useState } from "react";
import { createFileRoute } from "@tanstack/react-router";
import { ActionDock } from "@/components/studio/action-dock";
import { ClipBin } from "@/components/studio/clip-bin";
import { EmptyState } from "@/components/studio/empty-state";
import { StudioHeader } from "@/components/studio/header";
import { Inspector } from "@/components/studio/inspector";
import { ReelPlan } from "@/components/studio/reel-plan";
import { SettingsDialog } from "@/components/studio/settings-dialog";
import { TooltipProvider } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useStudio } from "@/lib/store";

export const Route = createFileRoute("/")({ component: Home });

function Home() {
  const hydrate = useStudio((s) => s.hydrate);
  const ingestFiles = useStudio((s) => s.ingestFiles);
  const clips = useStudio((s) => s.clips);
  const reels = useStudio((s) => s.reels);
  const job = useStudio((s) => s.job);
  const logs = useStudio((s) => s.logs);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const dirRef = useRef<HTMLInputElement>(null);
  const dragDepth = useRef(0);

  useEffect(() => {
    void hydrate();
  }, [hydrate]);

  const takeFiles = useCallback(
    (list: FileList | File[] | null) => {
      if (job || !list) return;
      const files = Array.from(list);
      if (!files.length) return;
      void ingestFiles(files);
    },
    [ingestFiles, job],
  );

  const onDragEnter = (e: React.DragEvent) => {
    e.preventDefault();
    if (job) return;
    dragDepth.current += 1;
    if (e.dataTransfer.types.includes("Files")) setDragging(true);
  };
  const onDragLeave = (e: React.DragEvent) => {
    e.preventDefault();
    dragDepth.current -= 1;
    if (dragDepth.current <= 0) {
      dragDepth.current = 0;
      setDragging(false);
    }
  };
  const onDragOver = (e: React.DragEvent) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = job ? "none" : "copy";
  };
  const onDrop = (e: React.DragEvent) => {
    e.preventDefault();
    dragDepth.current = 0;
    setDragging(false);
    if (!job) takeFiles(e.dataTransfer.files);
  };

  // Clips are session-only, but merged reels are restored from IndexedDB.
  // Keep the studio visible when there is saved output to download.
  const empty = clips.length === 0 && reels.length === 0;

  return (
    <TooltipProvider delayDuration={250}>
      <div
        className="flex min-h-dvh flex-col bg-bg text-fg"
        onDragEnter={onDragEnter}
        onDragLeave={onDragLeave}
        onDragOver={onDragOver}
        onDrop={onDrop}
      >
        <input
          ref={fileRef}
          type="file"
          accept="video/*,.mp4,.mov,.webm,.mkv,.avi,.m4v"
          multiple
          hidden
          onChange={(e) => {
            takeFiles(e.target.files);
            e.target.value = "";
          }}
        />
        <input
          ref={dirRef}
          type="file"
          multiple
          hidden
          webkitdirectory=""
          onChange={(e) => {
            takeFiles(e.target.files);
            e.target.value = "";
          }}
        />

        <StudioHeader
          onOpenFiles={() => fileRef.current?.click()}
          onOpenFolder={() => dirRef.current?.click()}
          onOpenSettings={() => setSettingsOpen(true)}
        />

        <main className="relative flex min-h-0 flex-1 flex-col">
          {empty ? (
            <EmptyState
              onOpenFiles={() => fileRef.current?.click()}
              onOpenFolder={() => dirRef.current?.click()}
            />
          ) : (
            <div className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto lg:grid-cols-[minmax(260px,320px)_minmax(0,1fr)] lg:overflow-hidden xl:grid-cols-[minmax(260px,320px)_minmax(0,1fr)_minmax(260px,320px)]">
              <ClipBin />
              <ReelPlan />
              <Inspector />
            </div>
          )}

          {dragging && (
            <div className="pointer-events-none absolute inset-3 z-20 flex items-center justify-center rounded-[var(--radius-xl)] bg-bg/80 shadow-[var(--shadow-border-hover)]">
              <p className="font-display text-2xl text-fg">Drop footage into the bin</p>
            </div>
          )}
        </main>

        {(!empty || job || logs.length > 0) && <ActionDock />}

        {job && empty && (
          <div
            className={cn("pointer-events-none fixed inset-x-0 bottom-20 flex justify-center px-4")}
          >
            <p className="rounded-full bg-surface-2 px-4 py-2 text-sm text-muted shadow-[var(--shadow-border)]">
              {job.label}
            </p>
          </div>
        )}

        <SettingsDialog open={settingsOpen} onOpenChange={setSettingsOpen} />
      </div>
    </TooltipProvider>
  );
}
