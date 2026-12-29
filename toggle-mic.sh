#!/usr/bin/env bash
PORT_FILE="/tmp/mirel_3d_port"
if [ -f "$PORT_FILE" ]; then
    PORT="$(cat "$PORT_FILE")"
    curl -s -X POST "http://127.0.0.1:${PORT}/mic_mute_toggle" >/dev/null 2>&1 && exit 0
fi
notify-send "Мирель" "Сначала открой Мирель (Super + M)."
