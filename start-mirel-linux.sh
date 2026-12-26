#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
LOG_FILE="mirel.log"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[Mirel Linux] Не найдено .venv/bin/python — сначала запусти ./install_linux.sh" | tee -a "$LOG_FILE"
  exit 1
fi

echo "=== [Mirel Linux] Старт $(date '+%Y-%m-%d %H:%M:%S') ===" | tee -a "$LOG_FILE"

# Проверка системных утилит (PipeWire + grim + Ollama)
for tool in pw-play pw-record pactl grim; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "[Mirel Linux] ПРЕДУПРЕЖДЕНИЕ: утилита '$tool' не найдена." | tee -a "$LOG_FILE"
  fi
done

# Проверка PyQt6 для прозрачного оверлея
if ! .venv/bin/python -c "import PyQt6.QtWidgets, PyQt6.QtWebEngineWidgets" >/dev/null 2>&1; then
  echo "[Mirel Linux] INFO: PyQt6 / PyQt6-WebEngine не установлены (будет fallback на Chromium)." | tee -a "$LOG_FILE"
  echo "[Mirel Linux] Для прозрачного оверлея: .venv/bin/pip install PyQt6 PyQt6-WebEngine" | tee -a "$LOG_FILE"
fi

# Проверка Ollama на 127.0.0.1:11434
if ! curl -sf --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  if command -v ollama >/dev/null 2>&1; then
    echo "[Mirel Linux] Запускаю ollama serve в фоне..." | tee -a "$LOG_FILE"
    nohup ollama serve >>"$LOG_FILE" 2>&1 &
    sleep 2
  else
    echo "[Mirel Linux] INFO: Ollama не найдена — будет использоваться облачный API." | tee -a "$LOG_FILE"
  fi
fi

exec .venv/bin/python mirel_3d.py >>"$LOG_FILE" 2>&1
