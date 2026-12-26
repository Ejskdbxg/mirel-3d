#!/usr/bin/env bash
cd /home/zyvoryx/.gemini/antigravity/scratch/ai-assistant || exit 1
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
LOG_FILE="mirel.log"
LOCK_FILE="${TMPDIR:-/tmp}/mirel_3d_instance.lock"
PID_FILE="${TMPDIR:-/tmp}/mirel_3d.pid"

# Анти-шторм: отбрасываем повторный Mod+M, если окно уже открыто (кроме --replace)
if [[ "$*" != *"--replace"* ]] && command -v flock >/dev/null 2>&1; then
  exec 9>>"$LOCK_FILE"
  if ! flock -n 9; then
    ACTIVE_PID="$(tr -d '[:space:]' < "$PID_FILE" 2>/dev/null || true)"
    TS="$(date '+%H:%M:%S')"
    HAS_WIN="yes"
    if [[ -n "${WAYLAND_DISPLAY:-}" ]] && command -v niri >/dev/null 2>&1; then
      HAS_WIN="$(".venv/bin/python" -c '
import json, subprocess, sys
pid = sys.argv[1] if len(sys.argv) > 1 else ""
try:
    ws = json.loads(subprocess.check_output(["niri", "msg", "-j", "windows"], timeout=1.5))
    found = any(
        (str(w.get("pid", "")) == pid and pid)
        or (w.get("app_id") in ("local.mirel.overlay", "Mirel3D"))
        or (w.get("title") == "Мирель 3D")
        for w in ws
    )
    print("yes" if found else "no")
except Exception:
    print("yes")
' "${ACTIVE_PID:-}" 2>/dev/null || echo "yes")"
    fi

    if [[ "$HAS_WIN" == "no" && -n "$ACTIVE_PID" ]]; then
      PROC_AGE="$(ps -o etimes= -p "$ACTIVE_PID" 2>/dev/null | tr -d '[:space:]' || echo "0")"
      STAMP_FILE="${TMPDIR:-/tmp}/mirel_3d_replace.stamp"
      NOW_SEC="$(date +%s)"
      LAST_REP="$(cat "$STAMP_FILE" 2>/dev/null || echo "0")"
      if [[ "${PROC_AGE:-0}" -ge 4 ]] && (( NOW_SEC - ${LAST_REP:-0} >= 3 )); then
        echo "$NOW_SEC" > "$STAMP_FILE"
        echo "[$TS] [overlay] single-instance: stale headless pid=$ACTIVE_PID (no window in niri), replacing via Mod+M" >> "$LOG_FILE"
        flock -u 9
        exec 9>&-
        exec "$0" --replace "$@"
      fi
    fi

    echo "[$TS] [overlay] single-instance: Mod+M duplicate dropped by start-mirel.sh (active pid=${ACTIVE_PID:-unknown})" >> "$LOG_FILE"
    exit 0
  fi
  flock -u 9
  exec 9>&-
fi

echo "=== [Mod+M] Старт $(date '+%Y-%m-%d %H:%M:%S') WAYLAND=${WAYLAND_DISPLAY:-'-'} ===" >> "$LOG_FILE"
PY_BIN=".venv/bin/python"
if [[ ! -x "$PY_BIN" ]]; then
  PY_BIN="$(command -v python3)"
fi
exec "$PY_BIN" mirel_3d.py "$@" >> "$LOG_FILE" 2>&1
