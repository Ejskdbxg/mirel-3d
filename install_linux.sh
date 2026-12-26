#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "=== Установка Мирель 3D (Linux) ==="
if [ ! -f config.json ] && [ -f config.example.json ]; then
    cp config.example.json config.json
fi
if [ ! -f memory.json ] && [ -f memory.example.json ]; then
    cp memory.example.json memory.json
fi

python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install requests edge-tts faster-whisper piper-tts numpy PyQt6 PyQt6-WebEngine torch sounddevice

chmod +x start-mirel.sh start-mirel-linux.sh toggle-mic.sh mirel_3d.py
echo ""
echo "Для полного управления ПК на Arch / CachyOS (Wayland / Niri) поставь системные пакеты:"
echo "  sudo pacman -S pipewire wireplumber grim playerctl brightnessctl wtype"
echo ""
echo "Готово! Запускай: ./start-mirel-linux.sh"
echo "Для зрения по экрану впиши свой OpenRouter ключ в config.json."
