import { FolderOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useStudio } from "@/lib/store";

type Props = {
  onOpenFiles: () => void;
  onOpenFolder: () => void;
};

export function EmptyState({ onOpenFiles, onOpenFolder }: Props) {
  const loadSamples = useStudio((s) => s.loadSamples);
  const job = useStudio((s) => s.job);

  return (
    <div className="flex h-full min-h-[420px] flex-col items-center justify-center px-6 py-12 text-center">
      <SlateMark />
      <p className="mt-8 text-[11px] font-medium tracking-[0.28em] text-muted uppercase">
        Daily assembly
      </p>
      <h2 className="font-display mt-2 max-w-md text-4xl leading-[1.1] font-medium tracking-tight text-fg sm:text-5xl">
        Drop the day’s footage.
      </h2>
      <p className="mt-4 max-w-md text-pretty text-sm leading-relaxed text-muted">
        Rushes sorts clips by recording time, spot-checks them for browser decode/truncation
        problems, then splices chronological reels at the part length you choose. Optional stillness
        scanning is diagnostic only. Nothing leaves this browser.
      </p>
      <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
        <Button onClick={onOpenFiles} disabled={!!job}>
          Add clips
        </Button>
        <Button variant="secondary" onClick={onOpenFolder} disabled={!!job}>
          <FolderOpen />
          Open folder
        </Button>
        <Button variant="ghost" onClick={() => void loadSamples()} disabled={!!job}>
          Load sample rushes
        </Button>
      </div>
    </div>
  );
}

function SlateMark() {
  return (
    <svg
      width="120"
      height="108"
      viewBox="0 0 120 108"
      fill="none"
      aria-hidden="true"
      className="text-accent"
    >
      <rect x="8" y="32" width="104" height="68" rx="6" className="fill-surface-2" />
      <rect
        x="8"
        y="32"
        width="104"
        height="68"
        rx="6"
        stroke="currentColor"
        strokeOpacity="0.35"
      />
      <path
        d="M14 32 L28 8 H106 L92 32"
        className="fill-surface-2"
        stroke="currentColor"
        strokeOpacity="0.45"
      />
      <path d="M28 8 L42 32" stroke="currentColor" strokeOpacity="0.55" />
      <path d="M48 8 L62 32" stroke="currentColor" strokeOpacity="0.55" />
      <path d="M68 8 L82 32" stroke="currentColor" strokeOpacity="0.55" />
      <path d="M88 8 L102 32" stroke="currentColor" strokeOpacity="0.55" />
      <text
        x="20"
        y="62"
        fill="currentColor"
        fillOpacity="0.8"
        fontFamily="Fraunces Variable, serif"
        fontSize="16"
      >
        RUSHES
      </text>
      <text
        x="20"
        y="82"
        fill="currentColor"
        fillOpacity="0.45"
        fontFamily="IBM Plex Sans, sans-serif"
        fontSize="8"
        letterSpacing="2"
      >
        SCENE 01 TAKE 01
      </text>
    </svg>
  );
}
