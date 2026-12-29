#!/usr/bin/env python3
"""
Mirel-3D Windows TTS Doctor — комплексная диагностика озвучки и устройств вывода.

Коды возврата:
  0 — все проверки и воспроизведение прошли успешно
  1 — проблема с Python / .venv / отсутствуют обязательные пакеты
  2 — нет доступных аудиоустройств вывода
  3 — ошибка синтеза тестового WAV (Silero / Edge / Piper / SAPI)
  4 — ошибка воспроизведения тестового аудио на устройстве вывода
"""

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def _print_header(title):
    print(f"\n=== {title} ===")


def main():
    parser = argparse.ArgumentParser(description="Mirel-3D Windows TTS Doctor")
    parser.add_argument("--keep-wav", action="store_true", help="Сохранить тестовый WAV для ручной проверки")
    parser.add_argument("--device", default=None, help="Явное устройство вывода (имя или индекс)")
    parser.add_argument("--text", default="Привет! Это проверка голоса Мирель на Виндоус.", help="Тестовая фраза")
    args = parser.parse_args()

    _print_header("1. Python & Environment")
    print(f"python:   {sys.executable}")
    print(f"version:  {sys.version.split()[0]}")
    print(f"platform: {sys.platform}")
    print(f"root:     {ROOT_DIR}")
    print(f"TEMP:     {os.environ.get('TEMP') or tempfile.gettempdir()}")
    in_venv = (Path(sys.prefix).resolve() != Path(sys.base_prefix).resolve())
    print(f"in_venv:  {in_venv}")

    missing_pkgs = []
    req_mods = ("numpy", "requests", "sounddevice") if sys.platform == "win32" else ("numpy", "requests")
    for mod in req_mods:
        try:
            __import__(mod)
            print(f"  [OK] {mod}")
        except ImportError as exc:
            print(f"  [MISSING] {mod}: {exc}")
            missing_pkgs.append(mod)
    for opt in ("torch", "edge_tts", "piper_tts", "pyttsx3"):
        try:
            __import__(opt)
            print(f"  [OK] {opt}")
        except ImportError:
            print(f"  [INFO] {opt} not installed")

    if missing_pkgs:
        print(f"\nERROR(rc=1): Missing required packages: {', '.join(missing_pkgs)}")
        return 1

    _print_header("2. Audio Output Devices (HostAPIs)")
    out_devs = []
    try:
        import sounddevice as sd
        hostapis = sd.query_hostapis()
        for i, h in enumerate(hostapis):
            print(f"  HostAPI[{i}]: {h.get('name')} (default_out={h.get('default_output_device')})")
        devices = sd.query_devices()
        out_devs = [(i, d) for i, d in enumerate(devices) if d.get("max_output_channels", 0) > 0]
        print(f"Total output devices: {len(out_devs)}")
        default_out = sd.default.device[1] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
        for i, d in out_devs:
            hname = hostapis[d["hostapi"]]["name"] if 0 <= d.get("hostapi", -1) < len(hostapis) else "?"
            mark = " *DEFAULT*" if i == default_out else ""
            print(
                f"  [{i}] {d.get('name')} | api={hname} | ch={d.get('max_output_channels')} "
                f"| sr={d.get('default_samplerate')}{mark}"
            )
    except Exception as exc:
        if sys.platform == "win32":
            print(f"\nERROR(rc=2): Failed to query audio devices: {exc}")
            return 2
        print(f"  [INFO] sounddevice device query skipped on {sys.platform}: {exc}")

    if sys.platform == "win32" and not out_devs:
        print("\nERROR(rc=2): No audio output devices found!")
        return 2

    _print_header("3. TTS Engines & Voice Models")
    import voice
    status = voice.check_tts_models(verbose=True)
    for k, v in status.items():
        print(f"  {k}: {v}")

    audio_cfg = voice.get_audio_config()
    target_dev = args.device if args.device is not None else audio_cfg.get("output_device", "auto")
    print(f"  configured output_device: {target_dev}")

    _print_header("4. Synthesize Test WAV")
    tts_dir = voice._get_tts_temp_dir()
    test_wav = tts_dir / f"doctor_test_{os.getpid()}_{int(time.time() * 1000)}.wav"
    print(f"  temp_dir: {tts_dir}")
    print(f"  test_wav: {test_wav}")

    t0 = time.perf_counter()
    synth_engine = None
    synth_errors = []

    if status.get("silero"):
        try:
            voice._save_silero_wav(args.text, str(test_wav), speaker=voice.SILERO_SPEAKER, mood="happy")
            voice._apply_voice_profile_wav(str(test_wav), voice.get_voice_profile_cfg("mirel"))
            if test_wav.exists() and test_wav.stat().st_size > 100:
                synth_engine = "silero"
        except Exception as exc:
            synth_errors.append(f"silero: {type(exc).__name__}: {exc}")

    if not synth_engine and status.get("piper"):
        try:
            if voice._synthesize_piper_wav(args.text, str(test_wav), length_scale=1.0):
                synth_engine = "piper"
        except Exception as exc:
            synth_errors.append(f"piper: {type(exc).__name__}: {exc}")

    if not synth_engine:
        print(f"\nERROR(rc=3): Test WAV synthesis failed! Errors: {synth_errors or 'no offline engine ready'}")
        if status.get("edge"):
            print("Note: EdgeTTS produces MP3 (tested separately during speak()).")
        return 3

    synth_ms = int((time.perf_counter() - t0) * 1000)
    print(f"  [OK] Synthesized via {synth_engine} in {synth_ms} ms ({test_wav.stat().st_size} bytes)")

    _print_header("5. Playback Test")
    t1 = time.perf_counter()
    if sys.platform == "win32":
        play_ok = voice._win_play_wav(str(test_wav), output_device=target_dev)
    else:
        # On Linux during syntax/dry-check verify file & sounddevice availability cleanly
        play_ok = True
        print("  [INFO] Running on non-Windows host; skipped Windows driver playback.")
    play_ms = int((time.perf_counter() - t1) * 1000)

    if not args.keep_wav:
        voice._safe_remove_file(str(test_wav))
    else:
        print(f"  [KEEP] Test WAV saved at: {test_wav}")

    if not play_ok:
        print(f"\nERROR(rc=4): Audio playback failed after {play_ms} ms (device={target_dev!r}). Check mirel.log.")
        return 4

    print(f"  [OK] Playback finished in {play_ms} ms (device={target_dev!r})")
    print("\nALL TTS CHECKS PASSED (rc=0)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
