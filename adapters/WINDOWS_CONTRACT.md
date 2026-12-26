# Контракт адаптеров для переноса на Windows (Этап 2)

Текущий этап разработки — **Linux-first** (`adapters/overlay.py`, `adapters/screen.py`, `adapters/audio.py`, `adapters/system_control.py`).
На втором этапе бизнес-логика в `brain.py`, `worker.py`, `voice.py` и `viewer3d/index.html` **не переписывается** — подключаются только Windows-реализации следующих контрактов:

| Адаптер | Контракт функций | Windows-реализация |
| --- | --- | --- |
| `adapters/overlay.py` | `is_pyqt6_available()`, `launch_overlay(url)` | `PyQt6` + `QWebEngineView`, `WA_TranslucentBackground`, `WindowStaysOnTopHint`, `WindowTransparentForInput`, учёт панели задач через `QGuiApplication.screens()[i].availableGeometry()` |
| `adapters/screen.py` | `get_active_window_title() -> str`, `capture_full_screen(out_path) -> bool` | `GetForegroundWindow` + `GetWindowTextW` (ctypes), `mss` или `PIL.ImageGrab.grab(all_screens=True)` |
| `adapters/audio.py` | `backend_name()`, `check_audio_tools()`, `get_default_output_name()` | `sounddevice` (WASAPI / default device), пауза/echo guard без тихого отката на SAPI без лога |
| `adapters/system_control.py` | `run_extended_action(type, value)`, `consume_pending_destructive(text)` | `taskkill` / `Get-Process` / `AppActivate` / `ShowWindowAsync` / `Get-Clipboard` / `Set-Clipboard` |
| Гибридный игровой профиль | `detect_running_game(config)` | `tasklist /FO CSV /NH` + приоритет облачного API при активной игре |

## Инварианты для обоих профилей
- Нет UI-тумблеров вкл/выкл для базовых режимов (ходьба, зрение, микрофон всегда активны).
- `privacy_blocklist` и `vad` настраиваются только через `config.json`.
- Все ошибки адаптеров пишутся в `mirel.log` и не роняют `worker.py` / `viewer3d`.
