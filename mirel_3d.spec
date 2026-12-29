# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

block_cipher = None
ROOT = Path(SPECPATH)

datas = [
    (str(ROOT / "viewer3d"), "viewer3d"),
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "minecraft_bot"), "minecraft_bot"),
    (str(ROOT / "config" / "app_aliases.json"), "config"),
    (str(ROOT / "config.example.json"), "."),
    (str(ROOT / "memory.example.json"), "."),
]

for vfile in ("ru_RU-irina-medium.onnx", "ru_RU-irina-medium.onnx.json", "v4_ru.pt"):
    vp = ROOT / "voices" / vfile
    if vp.exists():
        datas.append((str(vp), "voices"))

binaries = []
hiddenimports = [
    "worker",
    "assistant",
    "brain",
    "voice",
    "game_player",
    "reminders",
    "system_control",
    "adapters",
    "adapters.overlay",
    "adapters.screen",
    "adapters.audio",
    "adapters.memory_rag",
    "adapters.web_tools",
    "adapters.arch_wiki",
    "adapters.minecraft_bridge",
    "adapters.notifications",
    "adapters.computer_use",
    "adapters.calendar_google",
    "drawing_engine",
    "sqlite3",
    "numpy",
    "requests",
    "edge_tts",
    "sounddevice",
    "PIL",
    "PIL.ImageGrab",
    "pyautogui",
    "pycaw",
    "pycaw.pycaw",
    "comtypes",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "piper",
    "piper_tts",
    "PyQt6",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "PyQt6.QtWebEngineWidgets",
    "PyQt6.QtWebEngineCore",
    "torch",
]

for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "piper", "piper_tts", "sounddevice", "edge_tts", "PyQt6", "PyQt6.QtWebEngineWidgets"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

hiddenimports += collect_submodules("comtypes")
hiddenimports += collect_submodules("adapters")

a = Analysis(
    ["mirel_3d.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=list(dict.fromkeys(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "gi"],
    noarchive=False,
)

# Guarantee personal config.json / memory.json / history.json / DB / logs are NEVER packed inside the binary
a.datas = [
    item for item in a.datas
    if Path(item[0]).name not in (
        "config.json", "memory.json", "history.json", "memory_rag.db",
        "mirel.log", "telegram.session", "telegram_config.json", "app_aliases.user.json",
        "google_calendar_credentials.json", "google_calendar_token.json", "gallery.json",
    )
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="mirel_3d",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=None,
)
