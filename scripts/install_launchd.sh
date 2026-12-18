#!/bin/bash
# Start the collector at login (macOS). Undo with: scripts/install_launchd.sh remove
set -euo pipefail
label=local.tripsignal.collector
root="$(cd "$(dirname "$0")/.." && pwd)"
plist="$HOME/Library/LaunchAgents/$label.plist"

launchctl bootout "gui/$UID/$label" 2>/dev/null || true
if [ "${1:-}" = remove ]; then
  rm -f "$plist"
  echo "Removed. Collected data was kept."
  exit 0
fi

case "$root/" in
  "$HOME/Documents/"*|"$HOME/Desktop/"*|"$HOME/Downloads/"*)
    echo "macOS blocks background programs from this folder. Move the project to $HOME/tripsignal first." >&2
    exit 1;;
esac

python=
for p in python3 python3.14 python3.13 python3.12 python3.11 /opt/homebrew/bin/python3; do
  if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python="$("$p" -c 'import sys; print(sys.executable)')"; break
  fi
done
[ -n "$python" ] || { echo "Python 3.11 or newer is needed." >&2; exit 1; }

mkdir -p "$(dirname "$plist")" "$root/data"
"$python" - "$plist" "$label" "$root" "$python" <<'PY'
import plistlib, sys
path, label, root, python = sys.argv[1:]
with open(path, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [f"{root}/tripsignal", "run", "--service"],
        "EnvironmentVariables": {"TRIPSIGNAL_PYTHON": python},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 60,
        "StandardOutPath": f"{root}/data/collector.log",
        "StandardErrorPath": f"{root}/data/collector.log",
    }, f)
PY
launchctl bootstrap "gui/$UID" "$plist"
echo "Installed. Check it with: ./tripsignal status"
