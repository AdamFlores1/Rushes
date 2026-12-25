# Rushes Python engine launcher.
#
# Explicitly selects Python 3.13 via the py launcher — the latest version with
# prebuilt dependency wheels (notably Pillow) on Windows. This prevents the
# project from silently falling back to an unsupported interpreter such as
# Python 3.15, which cannot install moviepy's dependencies from wheel.
#
# Usage:
#   ./run-engine.ps1 -d "C:\path\to\footage" -n
#   ./run-engine.ps1 -d . -r --verify --max-part-seconds 600
#
# Do NOT add a param() block here: making this an advanced script makes
# PowerShell bind -d to -Debug and reject -o as ambiguous. The automatic
# $args variable forwards every argument to the engine verbatim.
$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Error "The Python launcher (py.exe) is not on PATH. Install Python and ensure 'py' is available."
    exit 1
}

& py -3.13 "$PSScriptRoot\engine\video_merger.py" @args
exit $LASTEXITCODE
