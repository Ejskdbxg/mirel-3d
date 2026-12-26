"""
ОС-адаптеры Mirel-3D (Linux-first архитектура).

Ядро (brain.py, worker.py, voice.py, assistant.py) не должно напрямую
импортировать Windows-специфичные пакеты — вся платформенная логика
изолирована здесь:
  - adapters.overlay        — прозрачный оверлей (PyQt6 / QWebEngineView)
  - adapters.screen         — захват экрана и активное окно
  - adapters.audio          — вывод/запись звука и устройства
  - adapters.system_control — окна, буфер, файлы, процессы, питание
"""

import sys

PLATFORM = "win32" if sys.platform == "win32" else ("darwin" if sys.platform == "darwin" else "linux")
IS_LINUX = PLATFORM == "linux"
IS_WINDOWS = PLATFORM == "win32"
