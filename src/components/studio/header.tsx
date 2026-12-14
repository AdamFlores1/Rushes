import { Clapperboard, FolderOpen, Settings2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useStudio } from "@/lib/store";

type Props = {
  onOpenFiles: () => void;
  onOpenFolder: () => void;
  onOpenSettings: () => void;
};

export function StudioHeader({ onOpenFiles, onOpenFolder, onOpenSettings }: Props) {
  const job = useStudio((s) => s.job);
  const loadSamples = useStudio((s) => s.loadSamples);
  const clips = useStudio((s) => s.clips.length);

  return (
    <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3 sm:px-6">
      <div className="flex items-center gap-3">
        <span className="flex size-10 items-center justify-center rounded-[var(--radius-sm)] bg-surface-2 shadow-[var(--shadow-border)]">
          <Clapperboard className="size-4 text-accent" strokeWidth={1.6} />
        </span>
        <div>
          <p className="text-[10px] font-medium tracking-[0.22em] text-muted uppercase">
            Cutting room
          </p>
          <h1 className="font-display text-2xl leading-none font-medium tracking-tight text-fg">
            Rushes
          </h1>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {clips > 0 && (
          <>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void loadSamples()}
              disabled={!!job}
            >
              Load samples
            </Button>
            <Button variant="ghost" size="sm" onClick={onOpenFolder} disabled={!!job}>
              <FolderOpen />
              Folder
            </Button>
            <Button variant="secondary" size="sm" onClick={onOpenFiles} disabled={!!job}>
              Add clips
            </Button>
          </>
        )}
        <Button
          variant="ghost"
          size="icon"
          onClick={onOpenSettings}
          disabled={!!job}
          aria-label="Settings"
        >
          <Settings2 />
        </Button>
      </div>
    </header>
  );
}
