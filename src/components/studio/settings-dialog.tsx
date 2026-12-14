import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { DEFAULT_MAX_PART_SECONDS } from "@/lib/video/types";
import { useStudio } from "@/lib/store";
import { formatDuration } from "@/lib/video/format";
import { cn } from "@/lib/utils";

const PART_PRESETS = [
  { label: "10s", value: 10 },
  { label: "30s", value: 30 },
  { label: "2m", value: 120 },
  { label: "5m", value: 300 },
  { label: "20m", value: DEFAULT_MAX_PART_SECONDS },
];

type Props = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
};

export function SettingsDialog({ open, onOpenChange }: Props) {
  const settings = useStudio((s) => s.settings);
  const setSettings = useStudio((s) => s.setSettings);
  const [outputDraft, setOutputDraft] = useState(settings.outputBase);

  useEffect(() => {
    if (open) setOutputDraft(settings.outputBase);
  }, [open, settings.outputBase]);

  const commitOutputName = () => {
    const next = outputDraft.trim() || "merged.webm";
    if (next !== settings.outputBase) setSettings({ outputBase: next });
    // A mid-job change is refused; show the name that is actually active.
    setOutputDraft(useStudio.getState().settings.outputBase);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Room settings</DialogTitle>
          <DialogDescription>
            Part cap, output height, optional stillness diagnostics, and rebuild behavior.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-5">
          <fieldset className="space-y-2">
            <Label>Part length · {formatDuration(settings.maxPartSeconds)}</Label>
            <div className="flex flex-wrap gap-1.5">
              {PART_PRESETS.map((p) => (
                <Button
                  key={p.value}
                  type="button"
                  size="sm"
                  variant={settings.maxPartSeconds === p.value ? "default" : "secondary"}
                  onClick={() => setSettings({ maxPartSeconds: p.value })}
                >
                  {p.label}
                </Button>
              ))}
            </div>
          </fieldset>

          <fieldset className="space-y-2">
            <Label>Output height</Label>
            <div className="flex gap-1.5">
              {([720, 1080] as const).map((h) => (
                <Button
                  key={h}
                  type="button"
                  size="sm"
                  variant={settings.targetHeight === h ? "default" : "secondary"}
                  onClick={() => setSettings({ targetHeight: h })}
                >
                  {h}p
                </Button>
              ))}
            </div>
            <p className="text-xs text-subtle">
              Scales by height only, aspect preserved. Mixed ratios are letterboxed onto a shared
              canvas.
            </p>
          </fieldset>

          <fieldset className="space-y-2">
            <Label htmlFor="freeze-min">
              Stillness diagnostic · {settings.freezeMinDuration.toFixed(0)}s
            </Label>
            <input
              id="freeze-min"
              type="range"
              min={2}
              max={20}
              step={1}
              value={settings.freezeMinDuration}
              onChange={(e) => setSettings({ freezeMinDuration: Number(e.target.value) })}
              className="w-full accent-accent"
            />
          </fieldset>

          <fieldset className="space-y-2">
            <Label htmlFor="output-base">Output name</Label>
            <Input
              id="output-base"
              value={outputDraft}
              onChange={(e) => setOutputDraft(e.target.value)}
              onBlur={commitOutputName}
              onKeyDown={(e) => {
                if (e.key === "Enter") e.currentTarget.blur();
              }}
            />
            <p className="text-xs text-subtle">
              Parts are written as {settings.outputBase.replace(/\.[^.]+$/, "")}_partN. Leave the
              field to apply the name.
            </p>
          </fieldset>

          <div className="rounded-[var(--radius-md)] bg-surface-2 p-3 shadow-[var(--shadow-border)]">
            <p className="text-sm text-fg">Large library?</p>
            <p className="mt-1 text-xs leading-relaxed text-subtle">
              Browser splicing plays and re-encodes footage in real time and keeps each finished
              part in memory. The local Python/FFmpeg version is faster and safer for long reels.
            </p>
            <Button asChild variant="secondary" size="sm" className="mt-3">
              <a href="/video-merger.py" download="Video merger.py">
                <Download />
                Download local merger
              </a>
            </Button>
          </div>

          <ToggleRow
            id="skip-preflight"
            label="Skip preflight"
            hint="Skip the automatic browser decode/truncation spot check. Stillness is never merge-blocking."
            checked={settings.skipPreflight}
            onCheckedChange={(v) => setSettings({ skipPreflight: v })}
          />
          <ToggleRow
            id="rebuild"
            label="Rebuild from scratch"
            hint="Reprocess every loaded clip from part 1. Use this when older footage is added after a previous splice."
            checked={settings.rebuild}
            onCheckedChange={(v) => setSettings({ rebuild: v })}
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}

function ToggleRow({
  id,
  label,
  hint,
  checked,
  onCheckedChange,
}: {
  id: string;
  label: string;
  hint: string;
  checked: boolean;
  onCheckedChange: (v: boolean) => void;
}) {
  return (
    <div
      className={cn(
        "flex items-start justify-between gap-4 rounded-[var(--radius-md)] bg-surface-2 p-3",
      )}
    >
      <div>
        <Label htmlFor={id} className="text-fg">
          {label}
        </Label>
        <p className="mt-1 text-xs text-subtle">{hint}</p>
      </div>
      <Switch id={id} checked={checked} onCheckedChange={onCheckedChange} />
    </div>
  );
}
