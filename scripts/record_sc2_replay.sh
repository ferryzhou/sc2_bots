#!/usr/bin/env bash
# Record a full 3D StarCraft II replay video using the installed Battle.net SC2
# client (via umu-run + GE-Proton) and gpu-screen-recorder.
#
# Run this from a normal terminal (with network access so SC2 can fetch older
# replay version data on first play). Close SC2 (or press Ctrl+C) when the
# replay finishes to finalize the MP4.
#
# Usage:
#   ./scripts/record_sc2_replay.sh <replay.SC2Replay> [output_3d.mp4]

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <replay.SC2Replay> [output_3d.mp4]" >&2
  exit 1
fi

REPLAY_SRC="$(realpath "$1")"
if [[ ! -f "$REPLAY_SRC" ]]; then
  echo "Replay not found: $REPLAY_SRC" >&2
  exit 1
fi

REPLAY_NAME="$(basename "$REPLAY_SRC")"
OUT_MP4="${2:-${REPLAY_SRC%.SC2Replay}_3d.mp4}"
OUT_MP4="$(realpath -m "$OUT_MP4")"

PREFIX="$HOME/Games/battlenet"
SC2_DIR="$PREFIX/drive_c/Program Files (x86)/StarCraft II"
SWITCHER="$SC2_DIR/Support64/SC2Switcher_x64.exe"
MAPS_DST="$SC2_DIR/Maps"

# Locate the SC2 user Replays/Multiplayer folder in the Wine prefix
REPLAYS_DST="$(find "$PREFIX/drive_c/users/steamuser/Documents/StarCraft II/Accounts" \
  -type d -path '*/Replays/Multiplayer' 2>/dev/null | head -1)"
if [[ -z "$REPLAYS_DST" ]]; then
  REPLAYS_DST="$PREFIX/drive_c/users/steamuser/Documents/StarCraft II/Replays"
  mkdir -p "$REPLAYS_DST"
fi

# Sync custom ladder maps from headless SC2 if present
if [[ -d "$HOME/StarCraftII/Maps" ]]; then
  mkdir -p "$MAPS_DST"
  cp -n "$HOME/StarCraftII/Maps"/*.SC2Map "$MAPS_DST/" 2>/dev/null || true
fi

cp -f "$REPLAY_SRC" "$REPLAYS_DST/$REPLAY_NAME"

# Convert Linux path inside drive_c to Windows C:\ path
WIN_REPLAY="C:${REPLAYS_DST#"$PREFIX/drive_c"}/$REPLAY_NAME"
WIN_REPLAY="${WIN_REPLAY//\//\\}"

MONITOR="$(gpu-screen-recorder --list-monitors | head -1 | cut -d'|' -f1)"
MONITOR="${MONITOR:-eDP-1}"

echo "==> Recording monitor $MONITOR -> $OUT_MP4"
gpu-screen-recorder \
  -w "$MONITOR" \
  -f 60 \
  -q high \
  -k h264 \
  -a default_output \
  -o "$OUT_MP4" &
REC_PID=$!

cleanup() {
  if kill -0 "$REC_PID" 2>/dev/null; then
    echo "==> Finalizing 3D recording..."
    kill -INT "$REC_PID" 2>/dev/null || true
    wait "$REC_PID" 2>/dev/null || true
  fi
  echo "==> Saved: $OUT_MP4"
}
trap cleanup EXIT

echo "==> Launching StarCraft II with replay: $WIN_REPLAY"
echo "    (Close StarCraft II when finished to stop recording.)"
env \
  WINEPREFIX="$PREFIX" \
  PROTONPATH=GE-Proton \
  GAMEID=umu-battlenet \
  PROTON_VERB=run \
  umu-run "$SWITCHER" "$WIN_REPLAY"
