#!/usr/bin/env bash
# Install (or uninstall) the rdsync LaunchAgent on macOS.
#
#   ./install-macos.sh            install + start
#   ./install-macos.sh uninstall  stop + remove
#
# Runs as your user (not root).
set -euo pipefail

LABEL="com.rustdesk.rdsync"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RDSYNC_PY="$REPO/rdsync.py"
AGENTS="$HOME/Library/LaunchAgents"
PLIST="$AGENTS/$LABEL.plist"
LOG="$HOME/Library/Logs/rdsync.log"
UID_NUM="$(id -u)"

if [[ "${1:-}" == "uninstall" ]]; then
    launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed $PLIST"
    exit 0
fi

PYTHON="$(command -v python3 || true)"
[[ -n "$PYTHON" ]] || { echo "python3 not found on PATH" >&2; exit 1; }
[[ -f "$RDSYNC_PY" ]] || { echo "rdsync.py not found at $RDSYNC_PY" >&2; exit 1; }

mkdir -p "$AGENTS" "$(dirname "$LOG")"
sed -e "s#__PYTHON__#$PYTHON#g" \
    -e "s#__RDSYNC_PY__#$RDSYNC_PY#g" \
    -e "s#__LOG__#$LOG#g" \
    "$HERE/$LABEL.plist" > "$PLIST"

# modern (bootstrap) with fallback to legacy load
launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
if ! launchctl bootstrap "gui/$UID_NUM" "$PLIST" 2>/dev/null; then
    launchctl load -w "$PLIST"
fi
launchctl kickstart -k "gui/$UID_NUM/$LABEL" 2>/dev/null || true

echo "installed $PLIST"
echo "python : $PYTHON"
echo "logs   : $LOG   (tail -f to watch)"
echo "status : launchctl print gui/$UID_NUM/$LABEL | grep state"
