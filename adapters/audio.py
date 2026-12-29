"""
Адаптер аудио-ввода/вывода и авто-детектор музыки (Linux-first).

Linux: MPRIS (playerctl) + PipeWire (pw-play, pw-record, pactl) + лёгкий расчёт beat_energy (0..1) с дебаунсом.
Windows (контракт второго этапа): sounddevice / WASAPI + системный медиа-статус.
"""

import shutil
import subprocess
import sys
import time

IS_WINDOWS = sys.platform == "win32"

_music_playing_state = False
_music_candidate = None
_music_candidate_since = 0.0
_music_last_active_ts = 0.0
_smoothed_beat = 0.0
MUSIC_SILENCE_TTL_SEC = 4.0

_NON_MUSIC_PW_TOKENS = (
    "pw-play", "mirel", "vesktop", "discord", "venmic", "loopback",
    "webrtc", "teamspeak", "mumble", "zoom", "skype", "obs", "speech",
    "pulseaudio", "pipewire-media-session", "wireplumber",
)


def backend_name():
    return "windows-sounddevice" if IS_WINDOWS else "linux-pipewire"


def check_audio_tools():
    """Проверяет доступность системных аудио-утилит."""
    if IS_WINDOWS:
        try:
            import sounddevice  # noqa: F401
            return {"ok": True, "backend": "sounddevice", "missing": []}
        except ImportError:
            return {"ok": False, "backend": "sounddevice", "missing": ["sounddevice"]}
    missing = [tool for tool in ("pw-play", "pw-record", "pactl") if not shutil.which(tool)]
    return {"ok": len(missing) == 0, "backend": "pipewire", "missing": missing}


def get_default_output_name():
    if IS_WINDOWS:
        return "default"
    try:
        res = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=2, check=False)
        return res.stdout.strip() or "default"
    except Exception:
        return "default"


def list_input_sources():
    """Возвращает список микрофонных источников PipeWire/PulseAudio (без .monitor)."""
    if IS_WINDOWS or not shutil.which("pactl"):
        return []
    sources = []
    try:
        res = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=2, check=False)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                cols = line.split("\t")
                if len(cols) >= 2:
                    name = cols[1].strip()
                    if ".monitor" in name:
                        continue
                    state = cols[-1].strip() if len(cols) >= 5 else ""
                    spec = cols[3].strip() if len(cols) >= 4 else ""
                    sources.append({"name": name, "spec": spec, "state": state})
    except Exception:
        pass
    return sources


def resolve_input_source(preferred="auto"):
    """Определяет реальный PipeWire/PulseAudio источник микрофона (и избегает случайного .monitor)."""
    pref = str(preferred or "auto").strip()
    if IS_WINDOWS:
        return pref or "default"
    if pref and pref.lower() not in ("auto", "default"):
        return pref
    if shutil.which("pactl"):
        try:
            res = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True, timeout=2, check=False)
            src = res.stdout.strip()
            if src and ".monitor" not in src:
                return src
        except Exception:
            pass
    cands = list_input_sources()
    for c in cands:
        if "alsa_input." in c["name"]:
            return c["name"]
    if cands:
        return cands[0]["name"]
    return "default"


def probe_mic_level(duration_sec=1.2, input_device="auto"):
    """Быстро замеряет реальный уровень микрофона (RMS/Peak), чтобы отделить железо от VAD/STT."""
    import numpy as np
    src = resolve_input_source(input_device)
    if IS_WINDOWS:
        try:
            import sounddevice as sd
            data = sd.rec(int(16000 * duration_sec), samplerate=16000, channels=1, dtype="int16")
            sd.wait()
            f32 = data[:, 0].astype(np.float32) / 32768.0
            return {
                "ok": True, "source": src, "sample_rate": 16000,
                "bytes": int(data.size * 2),
                "rms": round(float(np.sqrt(np.mean(f32 * f32))), 5),
                "peak": round(float(np.max(np.abs(f32))), 5),
            }
        except Exception as exc:
            return {"ok": False, "source": src, "sample_rate": 16000, "error": str(exc)}
    cmd = ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16"]
    if src and src not in ("auto", "default"):
        cmd += ["--target", src]
    cmd.append("-")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        want = int(16000 * 2 * max(0.3, float(duration_sec)))
        raw = proc.stdout.read(want)
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        err = proc.stderr.read().decode("utf-8", errors="replace").strip() if proc.stderr else ""
        if not raw:
            return {"ok": False, "source": src, "sample_rate": 16000, "bytes": 0, "error": err or "empty pw-record stream"}
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        return {
            "ok": True,
            "source": src,
            "sample_rate": 16000,
            "bytes": len(raw),
            "rms": round(float(np.sqrt(np.mean(pcm * pcm))), 5),
            "peak": round(float(np.max(np.abs(pcm))), 5),
        }
    except Exception as exc:
        return {"ok": False, "source": src, "sample_rate": 16000, "bytes": 0, "error": str(exc)}


def _mpris_env():
    """Гарантирует наличие DBUS_SESSION_BUS_ADDRESS и XDG_RUNTIME_DIR при запуске из скриптов/GUI."""
    import os
    env = os.environ.copy()
    uid = os.getuid() if hasattr(os, "getuid") else 1000
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    env["XDG_RUNTIME_DIR"] = runtime_dir
    if not env.get("DBUS_SESSION_BUS_ADDRESS"):
        bus_sock = f"{runtime_dir}/bus"
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_sock}"
    return env


def _probe_mpris_playing():
    """Возвращает (is_playing, explicit_status_seen)."""
    env = _mpris_env()
    if shutil.which("playerctl"):
        try:
            res = subprocess.run(["playerctl", "-a", "status"], capture_output=True, text=True, timeout=1.2, check=False, env=env)
            if res.returncode == 0:
                lines = [l.strip() for l in res.stdout.splitlines() if l.strip()]
                if any("Playing" == l or "Playing" in l for l in lines):
                    return True, True
                if any(l in ("Paused", "Stopped") for l in lines):
                    return False, True
                return False, bool(lines)
            return False, False
        except Exception as exc:
            _log_music(f"MPRIS probe error (resetting inactive): {exc}")
            return False, False
    return False, False


def _log_music(msg):
    line = f"[music] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        from pathlib import Path
        log_file = Path(sys.executable).parent / "mirel.log" if getattr(sys, "frozen", False) else Path(__file__).parent.parent / "mirel.log"
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def list_mpris_players():
    """Возвращает активные MPRIS-плееры на Linux (playerctl -l или gdbus fallback с DBUS_SESSION_BUS_ADDRESS)."""
    if IS_WINDOWS:
        return []
    env = _mpris_env()
    if shutil.which("playerctl"):
        try:
            res = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=1.5, check=False, env=env)
            if res.returncode == 0:
                return [p.strip() for p in res.stdout.splitlines() if p.strip()]
        except Exception:
            pass
    if shutil.which("gdbus"):
        try:
            res = subprocess.run(
                [
                    "gdbus", "call", "--session",
                    "--dest", "org.freedesktop.DBus",
                    "--object-path", "/org/freedesktop/DBus",
                    "--method", "org.freedesktop.DBus.ListNames",
                ],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
                env=env,
            )
            if res.returncode == 0:
                import re
                return re.findall(r"org\.mpris\.MediaPlayer2\.([A-Za-z0-9_.\-]+)", res.stdout)
        except Exception:
            pass
    return []


def pick_mpris_player(preferred="spotify"):
    """Выбирает реальный музыкальный MPRIS-плеер (предпочитает spotify/муз. плееры, а не браузер/Telegram)."""
    players = list_mpris_players()
    if not players:
        return None
    env = _mpris_env()
    pref = str(preferred or "spotify").strip().lower()
    for p in players:
        if pref and pref in p.lower():
            return p
    music_apps = ("spotify", "vlc", "mpv", "audacious", "rhythmbox", "elisa", "clementine", "strawberry", "lollypop", "amberol")
    for p in players:
        low = p.lower()
        if any(m in low for m in music_apps):
            return p
    # Не берём Telegram/Firefox по умолчанию как музыкальный плеер, если они не активны со статусом Playing
    for p in players:
        try:
            if shutil.which("playerctl"):
                st = subprocess.run(["playerctl", "-p", p, "status"], capture_output=True, text=True, timeout=1.0, check=False, env=env)
                if st.returncode == 0 and "Playing" in st.stdout:
                    return p
        except Exception:
            pass
    return None


def mpris_command(action, player=None):
    """Выполняет playerctl (или gdbus) команду по выбранному плееру и возвращает (ok, rc, detail)."""
    act = str(action or "play-pause").strip().lower()
    if act == "resume":
        act = "play"
    env = _mpris_env()
    if shutil.which("playerctl"):
        cmd = ["playerctl"]
        if player:
            cmd += ["-p", str(player)]
        cmd.append(act)
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=2.0, check=False, env=env)
            detail = (res.stdout or res.stderr or "").strip()
            return (res.returncode == 0), res.returncode, detail
        except Exception as exc:
            return False, -1, str(exc)
    if shutil.which("gdbus") and player:
        method_map = {"play": "Play", "pause": "Pause", "play-pause": "PlayPause", "next": "Next", "previous": "Previous"}
        m_name = method_map.get(act)
        if m_name:
            dest = f"org.mpris.MediaPlayer2.{player}" if not str(player).startswith("org.mpris.") else str(player)
            try:
                res = subprocess.run(
                    [
                        "gdbus", "call", "--session",
                        "--dest", dest,
                        "--object-path", "/org/mpris/MediaPlayer2",
                        "--method", f"org.mpris.MediaPlayer2.Player.{m_name}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    check=False,
                    env=env,
                )
                return (res.returncode == 0), res.returncode, (res.stdout or res.stderr or "").strip()
            except Exception as exc:
                return False, -1, str(exc)
    return False, 127, "neither playerctl nor gdbus available"


def _probe_pipewire_active_streams():
    """Проверяет только реальные музыкальные/браузерные аудиопотоки PipeWire (игнорируя Discord/vesktop/venmic/озвучку)."""
    if not shutil.which("pactl"):
        return False
    try:
        res = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=1.2, check=False)
        if res.returncode != 0:
            return False
        blocks = res.stdout.split("Sink Input #")
        for blk in blocks[1:]:
            if "Corked: no" not in blk:
                continue
            meta_txt = []
            for line in blk.splitlines():
                low_line = line.lower()
                if any(k in low_line for k in ("application.name", "application.process.binary", "media.name", "media.role", "node.name")):
                    meta_txt.append(low_line)
            joined = " ".join(meta_txt)
            if any(tok in joined for tok in _NON_MUSIC_PW_TOKENS):
                continue
            return True
    except Exception as exc:
        _log_music(f"PipeWire stream probe error: {exc}")
    return False


def reset_music_state(reason="manual_reset"):
    """Принудительно сбрасывает состояние музыки в неактивное (idle)."""
    global _music_playing_state, _music_candidate, _music_candidate_since, _music_last_active_ts, _smoothed_beat
    prev = _music_playing_state
    _music_playing_state = False
    _music_candidate = None
    _music_candidate_since = 0.0
    _music_last_active_ts = 0.0
    _smoothed_beat = 0.0
    if prev:
        _log_music(f"state transition playing -> idle reason={reason}")


def _sample_pipewire_beat_energy():
    """Быстрый 80 мс замер RMS с default.monitor (без блокировок и тяжёлого FFT)."""
    if not shutil.which("pw-record"):
        return None
    sink = get_default_output_name()
    if not sink or sink == "default":
        return None
    try:
        import numpy as np
        proc = subprocess.Popen(
            [
                "pw-record", "--target", f"{sink}.monitor",
                "--rate", "16000", "--channels", "1", "--format", "s16", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            raw = proc.stdout.read(2560)  # 80 мс @ 16kHz s16
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if not raw or len(raw) < 640:
            return None
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(pcm * pcm)))
        return max(0.0, min(1.0, (rms - 0.004) / 0.14))
    except Exception:
        return None


def _probe_windows_music_playing():
    """Проверяет активное воспроизведение музыки на Windows 10/11 (pycaw сессии / заголовок Spotify/плееров)."""
    try:
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        sessions = AudioUtilities.GetAllSessions()
        for sess in sessions:
            proc = getattr(sess, "Process", None)
            if not proc:
                continue
            pname = (proc.name() or "").lower()
            if any(tok in pname for tok in _NON_MUSIC_PW_TOKENS):
                continue
            if any(m in pname for m in ("spotify", "chrome", "msedge", "firefox", "yandex", "vlc", "foobar", "aimp", "musicbee", "opera", "brave")):
                try:
                    meter = sess._ctl.QueryInterface(IAudioMeterInformation)
                    peak = float(meter.GetPeakValue())
                    if peak > 0.008:
                        return True, max(0.05, min(1.0, peak * 1.4))
                except Exception:
                    pass
    except Exception:
        pass
    try:
        res = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "Get-Process | Where-Object { $_.ProcessName -match 'Spotify|vlc|foobar2000|aimp' -and $_.MainWindowTitle -match ' - ' } | Select-Object -First 1 -ExpandProperty MainWindowTitle",
            ],
            capture_output=True, text=True, timeout=1.5, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return True, 0.42
    except Exception:
        pass
    return False, 0.0


def get_music_beat_state(gaming_safe=False, silence_ttl_sec=MUSIC_SILENCE_TTL_SEC):
    """
    Определяет воспроизведение музыки на Linux (MPRIS + фильтрованный PipeWire) и Windows (pycaw/плееры)
    и вычисляет сглаженную энергию бита beat_energy (0..1) со сбросом при паузе/ошибке и silence TTL.
    В gaming_safe отключает тяжёлый замер спектра/аудиопотока.
    """
    global _music_playing_state, _music_candidate, _music_candidate_since, _music_last_active_ts, _smoothed_beat

    now = time.monotonic()
    raw_playing = False
    mpris_playing = False
    mpris_explicit = False
    pw_stream = False
    sampled = None
    reset_reason = "no_signal"

    try:
        if IS_WINDOWS:
            if not gaming_safe:
                win_playing, win_energy = _probe_windows_music_playing()
                if win_playing:
                    raw_playing = True
                    sampled = win_energy
                    _music_last_active_ts = now
                else:
                    reset_reason = "windows_idle"
            else:
                mpris_playing, mpris_explicit = False, False
        else:
            mpris_playing, mpris_explicit = _probe_mpris_playing()
            if mpris_playing:
                raw_playing = True
                _music_last_active_ts = now
            else:
                pw_stream = _probe_pipewire_active_streams()
                if pw_stream:
                    if gaming_safe:
                        # В игровом режиме без MPRIS Playing не держим флаг по одному PipeWire
                        raw_playing = not mpris_explicit
                    else:
                        sampled = _sample_pipewire_beat_energy()
                        if sampled is not None and sampled > 0.025:
                            raw_playing = True
                            _music_last_active_ts = now
                        else:
                            reset_reason = "silence_rms"
                else:
                    reset_reason = "paused_or_stopped" if mpris_explicit else "no_active_stream"
    except Exception as exc:
        _log_music(f"get_music_beat_state error (resetting inactive): {exc}")
        if _music_playing_state:
            _log_music("state transition playing -> paused/idle reason=probe_error")
        _music_playing_state = False
        _music_candidate = None
        _smoothed_beat = 0.0
        return False, 0.0

    # Проверка silence TTL: если подтверждённого звука/Playing нет дольше TTL — принудительный сброс
    if _music_playing_state and not raw_playing and _music_last_active_ts > 0.0 and (now - _music_last_active_ts) >= float(silence_ttl_sec):
        _music_playing_state = False
        _music_candidate = None
        _smoothed_beat = 0.0
        _log_music(f"state transition playing -> paused/idle reason=silence_ttl({silence_ttl_sec:.1f}s) mpris={mpris_playing} pw={pw_stream}")
        return False, 0.0

    debounce_sec = 0.8 if (not raw_playing and mpris_explicit) else 1.4
    if raw_playing != _music_playing_state:
        if _music_candidate != raw_playing:
            _music_candidate = raw_playing
            _music_candidate_since = now
        elif (now - _music_candidate_since) >= debounce_sec:
            prev = _music_playing_state
            _music_playing_state = raw_playing
            _music_candidate = None
            if prev and not raw_playing:
                _log_music(f"state transition playing -> paused/idle reason={reset_reason} mpris={mpris_playing} pw={pw_stream}")
            elif not prev and raw_playing:
                _log_music(f"state transition idle -> playing reason={'mpris' if mpris_playing else 'pipewire'} mpris={mpris_playing} pw={pw_stream}")
    else:
        _music_candidate = None

    if not _music_playing_state:
        _smoothed_beat = 0.0
        return False, 0.0

    if gaming_safe:
        # В игровом режиме не трогаем PipeWire-монитор, даём ровный мягкий пульс
        target_e = 0.35
    else:
        if sampled is None:
            sampled = _sample_pipewire_beat_energy()
        if sampled is not None:
            target_e = sampled
        elif mpris_playing:
            import math
            target_e = 0.42 + 0.22 * (0.5 + 0.5 * math.sin(now * 3.8))
        else:
            target_e = 0.0

    _smoothed_beat = 0.55 * _smoothed_beat + 0.45 * max(0.0, min(1.0, float(target_e)))
    return True, round(float(_smoothed_beat), 3)


_CALL_APP_TOKENS = ("discord", "vesktop", "venmic", "zoom", "teams", "skype", "mumble", "teamspeak")


def is_voice_call_active():
    """
    Определяет, идёт ли сейчас голосовой звонок / войсчат (Discord, Vesktop, Zoom, Teams и т.д.).
    На Linux проверяет активные source-outputs в PipeWire/PulseAudio, на Windows — аудиосессии pycaw.
    """
    if IS_WINDOWS:
        try:
            from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
            for sess in AudioUtilities.GetAllSessions():
                proc = getattr(sess, "Process", None)
                if not proc:
                    continue
                pname = (proc.name() or "").lower()
                if any(tok in pname for tok in _CALL_APP_TOKENS):
                    try:
                        meter = sess._ctl.QueryInterface(IAudioMeterInformation)
                        if float(meter.GetPeakValue()) > 0.005:
                            return True, pname
                    except Exception:
                        pass
        except Exception:
            pass
        return False, ""

    if not shutil.which("pactl"):
        return False, ""
    try:
        res = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True, text=True, timeout=1.2, check=False)
        if res.returncode != 0:
            return False, ""
        blocks = res.stdout.split("Source Output #")
        for blk in blocks[1:]:
            if "Corked: yes" in blk or "Mute: yes" in blk:
                continue
            low = blk.lower()
            for tok in _CALL_APP_TOKENS:
                if tok in low:
                    return True, tok
    except Exception:
        pass
    return False, ""
