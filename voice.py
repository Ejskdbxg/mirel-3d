"""
Голос и слух Мирель (Урок 3 — быстрый локальный стек).

• speak(text) — озвучивает ответ локальным живым женским голосом Silero TTS v4
                (48 kHz, офлайн, голоса: xenia / kseniya / baya → pw-play).
                Если модели нет — запасной вариант через Piper TTS.
• listen()    — записывает твой микрофон (PipeWire pw-record) и переводит
                русскую речь в текст локально через faster-whisper (small).
"""

import asyncio
import collections
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from pathlib import Path

import numpy as np

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).parent
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))


def _log_voice(msg):
    """Пишет диагностику звука в stderr и в mirel.log без проглатывания ошибок."""
    line = f"[voice] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        log_file = BASE_DIR / "mirel.log"
        ts = time.strftime("%H:%M:%S")
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(f"[{ts}] {line}\n")
    except OSError:
        pass


def _resolve_voice_file(rel_name):
    p_ext = BASE_DIR / "voices" / rel_name
    if p_ext.exists():
        return p_ext
    return BUNDLE_DIR / "voices" / rel_name


SILERO_MODEL_PATH = _resolve_voice_file("v4_ru.pt")
SILERO_SPEAKER = "xenia"  # "xenia", "kseniya" или "baya"
SILERO_SAMPLE_RATE = 48000

PIPER_MODEL_PATH = _resolve_voice_file("ru_RU-irina-medium.onnx")
DEFAULT_EDGE_VOICE = "ru-RU-SvetlanaNeural"

WHISPER_MODEL = "small"
WHISPER_PROMPT = (
    "Мирель, Мирелька, Мерил, Кира, мирель выйди, выйди, отключись, я играть, я спать, спокойной ночи, я работать, сколько до нового года, включи снег, переведи буфер, что в буфере, прочитай буфер, напиши в телеграм, напиши в дискорд, открой, запусти, закрой, выруби, выключи, установи, спотифай, в спотифае, в спотифайне, в спотике, спотик, дискорд, стим, "
    "телеграм, громкость, яркость, музыка, плейлист, группу кино, кино звезда по имени солнце, пауза, дальше, назад, послушай экран, послушай звук, "
    "выключи пк, перезагрузи пк, выключи компьютер, перезагрузи систему, "
    "смотри со мной, смотрим вместе, что на экране, что за ошибка на экране, проверь логи, выстави новый патч на гитхаб, построй дом в майне, таймер, скриншот, режим игры."
)

HALLUCINATION_PHRASES = (
    "продолжение следует",
    "субтитры делал",
    "редактор субтитров",
    "подписывайтесь на канал",
    "спасибо за просмотр",
    "до новых встреч",
)

_whisper_instance = None
_silero_instance = None
_silero_lock = threading.Lock()
_piper_instance = None
_piper_lock = threading.Lock()
_current_player = None
_speech_lock = threading.Lock()
_speech_gen = 0
_edge_cooldown_until = 0.0
_fish_cooldown_until = 0.0
_speaking_event = threading.Event()
_last_speech_end_ts = 0.0
_last_barge_in_ts = 0.0
_queue_lock = threading.Lock()
_queue_cv = threading.Condition(_queue_lock)
_speech_queue = collections.deque()
_speech_worker_started = False
_current_utterance = None  # (norm_key, profile_id, done_evt)
_last_utterance = ("", "", 0.0)  # (norm_key, profile_id, ended_ts)
_TTS_DEDUP_WINDOW_SEC = 2.0
_active_voice_profile = "mirel"
_speech_event_cb = None

DEFAULT_AUDIO_CFG = {
    "primary_engine": "silero",
    "allow_robotic_fallback": False,
    "output_device": "auto",
    "input_device": "auto",
    "lip_sync_offset_ms": 0,
    "tts_gain": 1.0,
    "sfx_gain": 0.45,
    "fish_audio": {
        "enabled": False,
        "api_key": "",
        "model": "s3-pro-free",
        "reference_id": "",
        "timeout_sec": 12,
    },
}

DEFAULT_VOICE_PROFILES = {
    "mirel": {
        "edge_voice": "ru-RU-SvetlanaNeural",
        "silero_speaker": "xenia",
        "rate": "-4%",
        "pitch": "+2Hz",
        "piper_length_scale": 1.06,
        "resample_speed": 0.98,
        "gain": 0.88,
        "sapi_rate": -1,
        "f5_ref_audio": "",
    },
    "kira": {
        "edge_voice": "ru-RU-DariyaNeural",
        "silero_speaker": "baya",
        "rate": "+8%",
        "pitch": "+6Hz",
        "piper_length_scale": 0.92,
        "resample_speed": 1.06,
        "gain": 1.0,
        "sapi_rate": 1,
        "f5_ref_audio": "",
    },
}

_PHRASE_CACHE_DIR = Path(tempfile.gettempdir()) / "mirel_tts_cache"
_PHRASE_CACHE = {}  # (profile_id, normalized_text) -> Path
_PHRASE_CACHE_LOCK = threading.Lock()
_PRELOAD_LOCK = threading.Lock()
_PRELOADED_PROFILES = set()
_AUDIO_CFG_CACHE = {"mtime": -1.0, "data": None}
COMMON_PRELOAD_PHRASES = ("Секунду.", "Сейчас гляну.", "Готово.")


def get_audio_config():
    """Читает единый блок audio из config.json с кэшем по mtime (без лишнего дискового I/O)."""
    cfg_path = BASE_DIR / "config.json"
    try:
        mtime = cfg_path.stat().st_mtime if cfg_path.exists() else -1.0
    except OSError:
        mtime = -1.0
    if _AUDIO_CFG_CACHE["data"] is not None and _AUDIO_CFG_CACHE["mtime"] == mtime:
        return _AUDIO_CFG_CACHE["data"]

    out = dict(DEFAULT_AUDIO_CFG)
    out["fish_audio"] = dict(DEFAULT_AUDIO_CFG["fish_audio"])
    out["profiles"] = {k: dict(v) for k, v in DEFAULT_VOICE_PROFILES.items()}
    try:
        if cfg_path.exists():
            import json
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            audio = cfg.get("audio")
            if isinstance(audio, dict):
                for k in ("primary_engine", "allow_robotic_fallback", "output_device", "input_device", "lip_sync_offset_ms", "tts_gain", "sfx_gain"):
                    if k in audio:
                        out[k] = audio[k]
                if isinstance(audio.get("fish_audio"), dict):
                    out["fish_audio"].update(audio["fish_audio"])
                if isinstance(audio.get("profiles"), dict):
                    for pid, pdata in audio["profiles"].items():
                        if isinstance(pdata, dict):
                            base = out["profiles"].setdefault(pid.lower(), dict(DEFAULT_VOICE_PROFILES["mirel"]))
                            base.update(pdata)
            legacy = cfg.get("voice_profiles")
            if isinstance(legacy, dict):
                for pid, pdata in legacy.items():
                    if isinstance(pdata, dict):
                        base = out["profiles"].setdefault(pid.lower(), dict(DEFAULT_VOICE_PROFILES["mirel"]))
                        base.update(pdata)
    except Exception:
        pass
    _AUDIO_CFG_CACHE["mtime"] = mtime
    _AUDIO_CFG_CACHE["data"] = out
    return out


def get_voice_profile_cfg(profile_name=None):
    """Возвращает настройки голоса для персонажа (mirel / kira) с учётом audio.profiles."""
    pid = (profile_name or _active_voice_profile or "mirel").lower().strip()
    audio_cfg = get_audio_config()
    prof = dict(audio_cfg["profiles"].get(pid, DEFAULT_VOICE_PROFILES["mirel"]))
    prof["_profile_id"] = pid
    prof["_primary_engine"] = str(audio_cfg.get("primary_engine", "edge")).lower().strip()
    prof["_allow_robotic_fallback"] = bool(audio_cfg.get("allow_robotic_fallback", False))
    prof["_output_device"] = audio_cfg.get("output_device", "auto")
    prof["_lip_sync_offset_ms"] = int(audio_cfg.get("lip_sync_offset_ms", 0) or 0)
    prof["_tts_gain"] = float(audio_cfg.get("tts_gain", 1.0))
    prof["_sfx_gain"] = float(audio_cfg.get("sfx_gain", 0.45))
    prof["_fish_audio"] = dict(audio_cfg.get("fish_audio") or {})
    return prof


def check_tts_models(verbose=True):
    """Явная проверка целевого и доступных TTS-движков (F5-TTS / Fish / EdgeTTS / Silero) без тихого отката."""
    import importlib.util
    audio_cfg = get_audio_config()
    primary = str(audio_cfg.get("primary_engine", "edge")).lower().strip()
    allow_robotic = bool(audio_cfg.get("allow_robotic_fallback", False))

    fish_cfg = audio_cfg.get("fish_audio") or {}
    fish_ok = bool(fish_cfg.get("enabled") and (str(fish_cfg.get("api_key", "")).strip() or os.environ.get("FISH_API_KEY", "").strip()))
    f5_ok = importlib.util.find_spec("f5_tts") is not None
    silero_ok = SILERO_MODEL_PATH.exists() and importlib.util.find_spec("torch") is not None
    edge_ok = importlib.util.find_spec("edge_tts") is not None
    piper_ok = PIPER_MODEL_PATH.exists()
    sd_ok = importlib.util.find_spec("sounddevice") is not None

    status = {
        "primary_engine": primary,
        "allow_robotic_fallback": allow_robotic,
        "fish": fish_ok,
        "f5_tts": f5_ok,
        "edge": edge_ok,
        "silero": silero_ok,
        "piper": piper_ok,
        "sapi": False,
        "sounddevice": sd_ok,
    }
    if verbose:
        _log_voice(
            f"TTS startup check: primary={primary} allow_robotic_fallback={allow_robotic} | "
            f"FishAudio={'OK' if fish_ok else 'OFF'}, "
            f"EdgeTTS={'OK' if edge_ok else 'MISSING'}, "
            f"Silero={'OK' if silero_ok else 'OFF/no torch'} ({SILERO_MODEL_PATH.name}), "
            f"F5-TTS={'OK' if f5_ok else 'NOT_INSTALLED'}, "
            f"Piper={'OK(disabled)' if (piper_ok and not allow_robotic) else ('OK' if piper_ok else 'MISSING')}"
        )
        if primary in ("edge", "silero", "f5_tts", "fish") and not status.get(primary):
            _log_voice(f"ERROR: Target TTS engine '{primary}' is NOT ready on this node! Robotic fallback is blocked.")
    return status


def set_speech_event_callback(cb):
    """Регистрирует коллбэк синхронизации речи (play_start, play_end, stop)."""
    global _speech_event_cb
    _speech_event_cb = cb


def _emit_speech_event(ev_type, **payload):
    cb = _speech_event_cb
    if cb is not None:
        try:
            cb(ev_type, payload)
        except Exception as exc:
            _log_voice(f"speech_event_cb error ({ev_type}): {type(exc).__name__}: {exc}")


def _get_tts_temp_dir():
    """Возвращает безопасную директорию %TEMP%/mirel_tts для временных аудиофайлов."""
    tts_dir = Path(tempfile.gettempdir()) / "mirel_tts"
    tts_dir.mkdir(parents=True, exist_ok=True)
    return tts_dir


def _make_tts_temp_path(suffix=".wav", tag="tts"):
    """Генерирует уникальный путь во временной папке %TEMP%/mirel_tts без удержания дескриптора."""
    ext = suffix if str(suffix).startswith(".") else f".{suffix}"
    name = f"mirel_{tag}_{os.getpid()}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{ext}"
    return str(_get_tts_temp_dir() / name)


def _safe_remove_file(path, retries=5, delay_sec=0.12):
    """Удаляет временный аудиофайл с ретраями (на Windows winsound/winmm отпускают lock не мгновенно)."""
    if not path:
        return True
    p = Path(path)
    if not p.exists():
        return True
    last_exc = None
    for attempt in range(max(1, int(retries))):
        try:
            p.unlink()
            return True
        except PermissionError as exc:
            last_exc = exc
            time.sleep(delay_sec * (attempt + 1))
        except OSError as exc:
            last_exc = exc
            break
    _log_voice(f"temp_cleanup_warn file={p} err={type(last_exc).__name__}: {last_exc}")
    return False


def _compute_wav_envelope(wav_path, step_ms=50, max_frames=360):
    """Вычисляет лёгкую RMS-огибающую (0..1) каждые 50 мс для точного лип-синка по реальному звуку."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw != 2 or not frames or sr <= 0:
            return [], 0
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            pcm = pcm.reshape(-1, ch).mean(axis=1)
        duration_ms = int(len(pcm) * 1000.0 / sr)
        hop = max(1, int(sr * step_ms / 1000.0))
        vals = []
        for i in range(0, len(pcm), hop):
            chunk = pcm[i : i + hop]
            if chunk.size == 0:
                continue
            rms = float(np.sqrt(np.mean(chunk * chunk)))
            vals.append(rms)
            if len(vals) >= max_frames:
                break
        if not vals:
            return [], duration_ms
        peak = max(0.05, max(vals))
        norm = [round(min(1.0, max(0.0, v / peak)), 2) for v in vals]
        return norm, duration_ms
    except Exception:
        return [], 0


def set_active_voice_profile(profile_name):
    global _active_voice_profile
    _active_voice_profile = (profile_name or "mirel").lower().strip()


def is_speaking():
    """Возвращает True, пока Мирель прямо сейчас произносит фразу."""
    return _speaking_event.is_set()


def _speech_dedup_key(spoken):
    return re.sub(r"\s+", " ", re.sub(r"[^\wа-яё]+", " ", str(spoken or "").lower())).strip()


def stop_speaking():
    """Прерывает текущую озвучку, очищает очередь и немедленно закрывает рот (barge-in / stop)."""
    global _current_player, _speech_gen, _current_utterance
    with _queue_lock:
        _speech_gen += 1
        while _speech_queue:
            item = _speech_queue.popleft()
            if item[4] is not None:
                item[4].set()
        if _current_utterance is not None and _current_utterance[2] is not None:
            _current_utterance[2].set()
        _current_utterance = None
        _speaking_event.clear()
        _queue_cv.notify_all()
    _emit_speech_event("stop", immediate=True)
    with _speech_lock:
        proc = _current_player
        _current_player = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception as exc:
            _log_voice(f"stop_speaking proc.terminate warn: {exc}")
    if IS_WINDOWS:
        try:
            import sounddevice as sd
            sd.stop()
        except Exception as exc:
            _log_voice(f"stop_speaking sd.stop warn: {exc}")
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except Exception as exc:
            _log_voice(f"stop_speaking winsound warn: {exc}")
        try:
            import ctypes
            ctypes.windll.winmm.mciSendStringW("close all", None, 0, None)
        except Exception as exc:
            _log_voice(f"stop_speaking winmm warn: {exc}")


def _ru_plural(n, form1, form2, form5):
    """Выбирает правильное русское окончание: 1 градус, 2 градуса, 5 градусов."""
    n = abs(int(n)) % 100
    if 11 <= n <= 19:
        return form5
    last = n % 10
    if last == 1:
        return form1
    if 2 <= last <= 4:
        return form2
    return form5


EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "\U000024C2-\U0001F251"
    "]+",
    flags=re.UNICODE,
)

EMOTICON_RE = re.compile(
    r"(?:[:;=8][\-^']?[)D(PpOo/\\|3*]+|>\s*<\s*|\^\^|\^_\^|T_T|UwU|OwO|<3)",
    flags=re.IGNORECASE,
)


def clean_for_speech(text):
    """Убирает markdown, смайлики, эмодзи, *действия* и превращает °C, км/ч, % в русскую речь."""
    text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    # Убираем теги эмоций и ролеплей-действия вроде *подмигнула*, *моргает*, (улыбается)
    text = re.sub(r"\[(?:blush|angry|surprised|shock|sad|pout|love|smug|pose|wink|wave|happy|yawn|reach|smile)\]", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\*[^*\n]{1,40}\*", "", text)
    text = re.sub(
        r"\(\s*(?:подмиг\w*|морг\w*|улыб\w*|смущ\w*|сме[её]\w*|вздох\w*|покрасн\w*|хмур\w*|маха\w*|зева\w*)[^)]*\)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Убираем эмодзи и текстовые смайлики, чтобы Piper не пытался их прочитать
    text = EMOJI_RE.sub("", text)
    text = EMOTICON_RE.sub("", text)
    text = re.sub(r"[*_`~#>•✦🔊🔇🎙→■👁📡💬]", "", text)

    def repl_deg(m):
        raw_sign = (m.group(1) or "").strip()
        sign = "минус " if raw_sign == "-" else ("плюс " if raw_sign == "+" else "")
        num = int(m.group(2))
        return f"{sign}{num} {_ru_plural(num, 'градус', 'градуса', 'градусов')}"

    def repl_kmh(m):
        num = int(m.group(1))
        return f"{num} {_ru_plural(num, 'километр', 'километра', 'километров')} в час"

    def repl_ms(m):
        num = int(m.group(1))
        return f"{num} {_ru_plural(num, 'метр', 'метра', 'метров')} в секунду"

    def repl_pct(m):
        num = int(m.group(1))
        return f"{num} {_ru_plural(num, 'процент', 'процента', 'процентов')}"

    text = re.sub(r"([+\-]\s*)?(\d+)\s*°\s*[CСсc]?", repl_deg, text)
    text = re.sub(r"(\d+)\s*км\s*/\s*ч\.?", repl_kmh, text, flags=re.IGNORECASE)
    text = re.sub(r"(\d+)\s*м\s*/\s*с\.?", repl_ms, text, flags=re.IGNORECASE)
    text = re.sub(r"(\d+)\s*%", repl_pct, text)
    text = text.replace("%", " процентов")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _get_silero():
    """Загружает локальный голос Silero TTS v4 один раз и держит его в памяти."""
    global _silero_instance
    if _silero_instance is None:
        with _silero_lock:
            if _silero_instance is None:
                import torch

                torch.set_num_threads(6)
                model = torch.package.PackageImporter(str(SILERO_MODEL_PATH)).load_pickle(
                    "tts_models", "model"
                )
                model.to("cpu")
                _silero_instance = model
    return _silero_instance


_SILERO_TECH_WORDS = {
    "spotify": "спотифай",
    "discord": "дискорд",
    "telegram": "телеграм",
    "youtube": "ютуб",
    "steam": "стим",
    "obs": "о бэ эс",
    "niri": "нири",
    "wayland": "вэйланд",
    "linux": "линукс",
    "windows": "виндоус",
    "minecraft": "майнкрафт",
    "roblox": "роблокс",
    "firefox": "фаерфокс",
    "chrome": "хром",
    "chromium": "хромиум",
    "vscode": "вэ эс код",
    "epic": "эпик",
    "games": "геймс",
    "launcher": "лаунчер",
    "mirel": "Мирель",
    "kira": "Кира",
    "ok": "окей",
    "ai": "ай",
    "pc": "пэ ка",
    "fps": "эф пэ эс",
    "api": "а пи ай",
    "url": "ссылка",
    "id": "ай ди",
    "ctrl": "контрол",
    "alt": "альт",
    "shift": "шифт",
}
_LAT_TO_RU = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г",
    "h": "х", "i": "и", "j": "дж", "k": "к", "l": "л", "m": "м", "n": "н",
    "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
    "v": "в", "w": "в", "x": "кс", "y": "и", "z": "з",
}


def _prepare_silero_text(text):
    """Готовит текст для Silero v4_ru: заменяет латиницу, числа и отбрасывает пустые фрагменты (защита от ValueError)."""
    s = str(text or "").strip()
    if not s:
        return ""
    # Удаляем ссылки целиком
    s = re.sub(r"https?://\S+", " ссылка ", s)

    def _repl_word(m):
        w = m.group(0)
        low = w.lower()
        if low in _SILERO_TECH_WORDS:
            return _SILERO_TECH_WORDS[low]
        return "".join(_LAT_TO_RU.get(ch, ch) for ch in low)

    s = re.sub(r"[A-Za-z]+", _repl_word, s)
    # Простые числа -> числительные по цифрам для 5+ знаков или простая озвучка небольших чисел
    _digits = {"0": "ноль", "1": "один", "2": "два", "3": "три", "4": "четыре", "5": "пять", "6": "шесть", "7": "семь", "8": "восемь", "9": "девять"}
    _ones = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
    _teens = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
    _tens = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]
    _hundreds = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот"]

    def _num_to_ru(m):
        raw_num = m.group(0)
        val = int(raw_num)
        if val == 0:
            return "ноль"
        if val >= 1000:
            return " ".join(_digits[d] for d in raw_num)
        parts = []
        if val >= 100:
            parts.append(_hundreds[val // 100])
            val %= 100
        if 10 <= val <= 19:
            parts.append(_teens[val - 10])
        else:
            if val >= 20:
                parts.append(_tens[val // 10])
                val %= 10
            if val > 0:
                parts.append(_ones[val])
        return " ".join(p for p in parts if p)

    s = re.sub(r"\d+", _num_to_ru, s)
    s = re.sub(r"[^а-яА-ЯёЁ\s.,!?;:\-…]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not re.search(r"[а-яА-ЯёЁ]", s):
        return ""
    return s


_SILERO_MOOD_PROSODY = {
    "horror": ("fast", "high"),
    "shock": ("fast", "high"),
    "panic_shake": ("fast", "high"),
    "cover_eyes": ("fast", "high"),
    "cower": ("fast", "high"),
    "surprised": ("fast", "high"),
    "love": ("medium", "high"),
    "blushing": ("medium", "high"),
    "happy": ("fast", "high"),
    "wave": ("medium", "high"),
    "smug": ("fast", "medium"),
    "angry": ("fast", "medium"),
    "sad": ("slow", "low"),
    "pout": ("slow", "low"),
    "peek": ("slow", "medium"),
    "idle": ("medium", "medium"),
}


def _infer_text_mood(text, mood="idle"):
    m = str(mood or "idle").strip().lower()
    if m and m != "idle":
        return m
    raw = str(text or "").strip()
    if "!" in raw and "?" in raw:
        return "surprised"
    if raw.count("!") >= 2:
        return "happy"
    if "..." in raw or "…" in raw:
        return "sad"
    return "idle"


_INTERJECTION_PAUSE_RE = re.compile(
    r"\b(ой|ого|вау|хм|ну|слушай|кстати|ага|блин|хах|хех|эх|оу|ладно)\b([,!]?)\s+",
    re.IGNORECASE,
)


def _format_clause_breaks(clause):
    """Добавляет естественные микропаузы дыхания после междометий, запятых и тире."""
    s = clause.replace("&", " ").replace("<", " ").replace(">", " ")
    s = _INTERJECTION_PAUSE_RE.sub(lambda m: f"{m.group(1)}{m.group(2)} <break time=\"110ms\"/> ", s)
    s = re.sub(r"\s*(?:…|\.\.\.)\s*", ' <break time="220ms"/> ', s)
    s = re.sub(r"\s+[—\-]\s+", ' <break time="140ms"/> ', s)
    s = re.sub(r",\s+", ', <break time="85ms"/> ', s)
    s = re.sub(r":\s+", ': <break time="120ms"/> ', s)
    s = re.sub(r"(?:<break\s+time=\"[^\"]+\"\s*/>\s*){2,}", '<break time="120ms"/> ', s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _build_silero_ssml(prep_text, mood="idle"):
    """Оборачивает текст в пофразовый SSML для Silero v4 с живой человеческой интонацией и паузами."""
    eff_mood = _infer_text_mood(prep_text, mood)
    base_rate, base_pitch = _SILERO_MOOD_PROSODY.get(eff_mood, ("medium", "medium"))
    parts = [p.strip() for p in re.split(r"(?<=[.!?…])\s+", str(prep_text or "").strip()) if p.strip()]
    if not parts:
        return None

    ssml_chunks = []
    for idx, part in enumerate(parts):
        safe = _format_clause_breaks(part)
        if not safe:
            continue
        p_rate, p_pitch = base_rate, base_pitch
        if part.endswith(("?!", "!?")):
            p_rate, p_pitch = "fast", "x-high"
        elif part.endswith("?"):
            p_rate = "medium" if base_rate == "slow" else base_rate
            p_pitch = "high"
        elif part.endswith("!"):
            if eff_mood not in ("sad", "pout"):
                p_rate = "fast"
                p_pitch = "high"
        elif part.endswith(("...", "…")):
            p_rate, p_pitch = "slow", "low"
        elif idx == 0 and len(parts) > 1 and eff_mood == "idle":
            p_rate, p_pitch = "medium", "high"

        if p_rate == "medium" and p_pitch == "medium":
            ssml_chunks.append(safe)
        else:
            ssml_chunks.append(f'<prosody rate="{p_rate}" pitch="{p_pitch}">{safe}</prosody>')

    if not ssml_chunks:
        return None
    joined = ' <break time="230ms"/> '.join(ssml_chunks)
    if "<prosody" not in joined and "<break" not in joined:
        return None
    return f"<speak>{joined}</speak>"


def _save_silero_wav(text, out_path, speaker=SILERO_SPEAKER, mood="idle"):
    prep = _prepare_silero_text(text)
    if not prep:
        raise ValueError("empty speakable cyrillic text after normalization")
    model = _get_silero()
    ssml = _build_silero_ssml(prep, mood=mood)
    audio = None
    if ssml:
        try:
            audio = model.apply_tts(
                ssml_text=ssml,
                speaker=speaker,
                sample_rate=SILERO_SAMPLE_RATE,
                put_accent=True,
                put_yo=True,
            )
        except Exception as exc:
            _log_voice(f"Silero SSML fallback to plain text: {type(exc).__name__}: {exc}")
            audio = None
    if audio is None:
        audio = model.apply_tts(
            text=prep,
            speaker=speaker,
            sample_rate=SILERO_SAMPLE_RATE,
            put_accent=True,
            put_yo=True,
        )
    pcm = (audio.numpy() * 32767.0).clip(-32768, 32767).astype(np.int16)
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SILERO_SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def _get_piper():
    """Загружает запасной локальный голос Piper один раз."""
    global _piper_instance
    if _piper_instance is None:
        with _piper_lock:
            if _piper_instance is None:
                try:
                    from piper_tts import PiperVoice
                except ImportError:
                    from piper import PiperVoice

                _piper_instance = PiperVoice.load(str(PIPER_MODEL_PATH))
    return _piper_instance


async def _synthesize_edge(text, out_path, voice, rate="+0%", pitch="+0Hz"):
    import edge_tts

    try:
        communicate = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await communicate.save(out_path)
    except Exception:
        # Безопасный фолбэк на стандартный женский голос, если выбранный голос/параметры недоступны
        communicate = edge_tts.Communicate(text, DEFAULT_EDGE_VOICE)
        await communicate.save(out_path)


def _resolve_sd_output_device(output_device):
    """Находит индекс устройства вывода для sounddevice по имени или индексу (или None = системное по умолчанию)."""
    if output_device is None:
        return None
    dev_str = str(output_device).strip()
    if not dev_str or dev_str.lower() in ("auto", "default"):
        return None
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        if dev_str.isdigit():
            idx = int(dev_str)
            if 0 <= idx < len(devices) and devices[idx].get("max_output_channels", 0) > 0:
                return idx
        low = dev_str.lower()
        for idx, d in enumerate(devices):
            if d.get("max_output_channels", 0) > 0 and low in str(d.get("name", "")).lower():
                return idx
        _log_voice(f"Output device '{output_device}' not found, using system default")
    except Exception as exc:
        _log_voice(f"Device query warning: {exc}")
    return None


def _apply_voice_profile_wav(wav_path, profile):
    """Постобработка WAV: скорость/тембр, fade-in/fade-out без щелчков, нормализация + tts_gain и хвост тишины."""
    speed = float(profile.get("resample_speed", 1.0))
    prof_gain = float(profile.get("gain", profile.get("volume", 1.0)))
    tts_gain = float(profile.get("_tts_gain", 1.0))
    total_gain = max(0.0, min(2.0, prof_gain * tts_gain))
    try:
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if sw != 2 or not frames:
            return
        audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if ch == 1:
            if abs(speed - 1.0) > 0.005 and audio.size > 16:
                new_len = max(1, int(round(audio.size / speed)))
                x_old = np.linspace(0.0, 1.0, audio.size, endpoint=False)
                x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
                audio = np.interp(x_new, x_old, audio)

            # Нормализация слишком громкого сигнала до применения множителя
            peak = float(np.max(np.abs(audio))) if audio.size else 0.0
            if peak > 0.92:
                audio = audio * (0.90 / peak)

            # Плавный fade-in (12 мс) и fade-out (18 мс) убирают щелчки в начале/конце фразы
            fi = min(audio.size // 4, int(sr * 0.012))
            fo = min(audio.size // 4, int(sr * 0.018))
            if fi > 2:
                audio[:fi] *= 0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, fi, dtype=np.float32)))
            if fo > 2:
                audio[-fo:] *= 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, fo, dtype=np.float32)))

            # Применяем раздельную громкость речи и мягкий лимитер без клиппинга
            audio = audio * total_gain
            max_after = float(np.max(np.abs(audio))) if audio.size else 0.0
            if max_after > 0.95:
                audio = np.tanh(audio)

            # Добавляем 140 мс тишины в хвост, чтобы аудиодрайвер Windows/Linux не обрезал последний слог
            pad = np.zeros(int(sr * 0.14), dtype=np.float32)
            audio = np.concatenate([audio, pad])
        pcm = np.clip(audio * 32767.0, -32768.0, 32767.0).astype(np.int16)
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(ch)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm.tobytes())
    except Exception as exc:
        _log_voice(f"postprocess warning: {exc}")


def _win_mci_error_text(winmm, rc):
    import ctypes
    buf = ctypes.create_unicode_buffer(256)
    winmm.mciGetErrorStringW(int(rc), buf, 256)
    return buf.value.strip() or f"mci_rc={rc}"


def _win_play_mp3(mp3_path, output_device="auto"):
    """Проигрывает MP3 на Windows встроенным winmm.dll с проверкой кода возврата MCI."""
    import ctypes

    if output_device and str(output_device).lower() not in ("auto", "default"):
        _log_voice(f"win_play_mp3 info: winmm uses Windows default output (requested={output_device!r})")
    winmm = ctypes.windll.winmm
    alias = f"mirel_tts_{os.getpid()}_{int(time.time() * 1000) % 100000}_{uuid.uuid4().hex[:4]}"
    path_escaped = str(mp3_path).replace('"', '')
    t0 = time.perf_counter()
    rc_open = winmm.mciSendStringW(f'open "{path_escaped}" type mpegvideo alias {alias}', None, 0, None)
    if rc_open != 0:
        err = _win_mci_error_text(winmm, rc_open)
        _log_voice(f"win_play_mp3 open failed file={mp3_path} rc={rc_open} err={err!r}")
        return False
    try:
        rc_play = winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
        play_ms = int((time.perf_counter() - t0) * 1000)
        if rc_play != 0:
            err = _win_mci_error_text(winmm, rc_play)
            _log_voice(f"win_play_mp3 play failed file={mp3_path} rc={rc_play} play_ms={play_ms} err={err!r}")
            return False
        _log_voice(f"win_play_mp3 ok file={mp3_path} play_ms={play_ms}")
        return True
    finally:
        winmm.mciSendStringW(f"close {alias}", None, 0, None)


def _win_sapi_speak(text, rate=0):
    """Надёжная офлайн-озвучка Windows через PowerShell System.Speech или pyttsx3."""
    safe_text = text.replace("'", "''").replace('"', " ")
    r = max(-5, min(5, int(rate)))
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.Rate = {r};"
        "$picked = $false;"
        "foreach($v in $s.GetInstalledVoices()){"
        "  if($v.Enabled -and $v.VoiceInfo.Culture.Name -like 'ru*' -and $v.VoiceInfo.Gender -eq 'Female'){"
        "    $s.SelectVoice($v.VoiceInfo.Name); $picked = $true; break"
        "  }"
        "};"
        "if(-not $picked){"
        "  foreach($v in $s.GetInstalledVoices()){"
        "    if($v.Enabled -and $v.VoiceInfo.Culture.Name -like 'ru*'){ $s.SelectVoice($v.VoiceInfo.Name); break }"
        "  }"
        "};"
        f"$s.Speak('{safe_text}')"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if res.returncode == 0:
            return True
        _log_voice(f"Windows SAPI PowerShell failed (rc={res.returncode}): {res.stderr.strip()}")
    except Exception as exc:
        _log_voice(f"Windows SAPI PowerShell exception: {exc}")

    # Вторичный фолбэк через pyttsx3, если установлен
    try:
        import pyttsx3
        eng = pyttsx3.init()
        eng.say(text)
        eng.runAndWait()
        return True
    except Exception as exc:
        _log_voice(f"Windows pyttsx3 fallback failed: {exc}")
        return False


def _win_play_wav(wav_path, output_device="auto"):
    """Надёжное воспроизведение WAV на Windows (sounddevice → ресемпл 48k/44.1kHz → winsound) с подробным логом."""
    t0 = time.perf_counter()
    try:
        import sounddevice as sd
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            frames = wf.readframes(wf.getnframes())
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            data = data.reshape(-1, ch)
        else:
            data = np.concatenate([data, np.zeros(int(sr * 0.08), dtype=np.float32)])
        dev_idx = _resolve_sd_output_device(output_device)
        dev_label = "default"
        host_label = "default"
        try:
            q_idx = dev_idx if dev_idx is not None else sd.default.device[1]
            if q_idx is not None and int(q_idx) >= 0:
                d_info = sd.query_devices(int(q_idx))
                h_info = sd.query_hostapis(int(d_info.get("hostapi", 0)))
                dev_label = f"{q_idx}:{d_info.get('name', '?')}"
                host_label = str(h_info.get("name", "?"))
        except Exception:
            pass

        try:
            sd.play(data, sr, device=dev_idx, blocking=True)
            play_ms = int((time.perf_counter() - t0) * 1000)
            _log_voice(f"win_play_wav ok backend=sounddevice dev={dev_label!r} hostapi={host_label!r} sr={sr} ch={ch} play_ms={play_ms}")
            return True
        except Exception as dev_exc:
            _log_voice(f"win_play_wav sounddevice failed dev={dev_label!r} hostapi={host_label!r} sr={sr} err={dev_exc}")
            if dev_idx is not None:
                try:
                    sd.play(data, sr, device=None, blocking=True)
                    play_ms = int((time.perf_counter() - t0) * 1000)
                    _log_voice(f"win_play_wav ok backend=sounddevice-default sr={sr} play_ms={play_ms}")
                    return True
                except Exception as def_exc:
                    _log_voice(f"win_play_wav sounddevice-default failed sr={sr} err={def_exc}")
            # Перебор стандартных частот Windows-драйверов (48000 / 44100 Гц)
            if ch == 1 and data.size > 16:
                for target_sr in (48000, 44100):
                    if sr == target_sr:
                        continue
                    try:
                        new_len = int(round(data.size * (float(target_sr) / sr)))
                        x_old = np.linspace(0.0, 1.0, data.size, endpoint=False)
                        x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
                        data_rs = np.interp(x_new, x_old, data).astype(np.float32)
                        sd.play(data_rs, target_sr, device=None, blocking=True)
                        play_ms = int((time.perf_counter() - t0) * 1000)
                        _log_voice(f"win_play_wav ok backend=sounddevice-resample sr={sr}->{target_sr} play_ms={play_ms}")
                        return True
                    except Exception as rs_exc:
                        _log_voice(f"win_play_wav resample {sr}->{target_sr} failed: {rs_exc}")
    except Exception as exc:
        _log_voice(f"win_play_wav sounddevice setup error file={wav_path}: {exc}")

    # Запасной вариант: встроенный winsound
    try:
        import winsound
        winsound.PlaySound(str(wav_path), winsound.SND_FILENAME)
        play_ms = int((time.perf_counter() - t0) * 1000)
        _log_voice(f"win_play_wav ok backend=winsound file={wav_path} play_ms={play_ms}")
        return True
    except Exception as exc:
        _log_voice(f"win_play_wav winsound failed file={wav_path}: {exc}")
        return False


def _linux_play_audio(audio_path, output_device="auto", my_gen=0, on_start=None):
    """Воспроизведение на Linux с точным моментом старта звука (audio_play_start)."""
    global _current_player
    dev_str = str(output_device or "auto").strip()
    custom_dev = bool(dev_str and dev_str.lower() not in ("auto", "default"))

    # Если выбран явный output_device для WAV — пробуем sounddevice
    if custom_dev and audio_path.endswith(".wav"):
        try:
            import sounddevice as sd
            dev_idx = _resolve_sd_output_device(dev_str)
            if dev_idx is not None:
                with wave.open(str(audio_path), "rb") as wf:
                    sr = wf.getframerate()
                    ch = wf.getnchannels()
                    frames = wf.readframes(wf.getnframes())
                data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                if ch > 1:
                    data = data.reshape(-1, ch)
                if on_start:
                    on_start()
                sd.play(data, sr, device=dev_idx, blocking=True)
                return
        except Exception as exc:
            _log_voice(f"Linux sounddevice warning ({exc}), falling back to pw-play/mpv")

    with _speech_lock:
        if my_gen != _speech_gen:
            return
        if audio_path.endswith(".mp3"):
            player_cmd = ["mpv", "--no-video", "--really-quiet", audio_path]
        elif custom_dev:
            player_cmd = ["pw-play", f"--target={dev_str}", audio_path]
        else:
            player_cmd = ["pw-play", audio_path]
        _current_player = subprocess.Popen(
            player_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc = _current_player
    if on_start:
        on_start()
    rc = proc.wait()
    if rc != 0 and custom_dev and not audio_path.endswith(".mp3") and my_gen == _speech_gen:
        _log_voice(f"pw-play target '{dev_str}' failed, retrying default output")
        with _speech_lock:
            _current_player = subprocess.Popen(["pw-play", audio_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            proc2 = _current_player
        proc2.wait()


def play_sfx(kind="ready", profile_name=None):
    """Проигрывает короткий мягкий звуковой эффект (учитывает audio.sfx_gain и output_device)."""
    def _worker():
        if is_speaking():
            return
        audio_cfg = get_audio_config()
        sfx_gain = float(audio_cfg.get("sfx_gain", 0.45))
        if sfx_gain <= 0.01:
            return
        out_dev = audio_cfg.get("output_device", "auto")
        tones = {
            "pat": [(660, 0.06), (880, 0.09)],
            "poke": [(390, 0.07)],
            "timer": [(784, 0.09), (988, 0.09), (1175, 0.14)],
            "ready": [(523, 0.07), (659, 0.10)],
        }
        seq = tones.get(kind, tones["ready"])
        sr = 24000
        parts = []
        for freq, dur in seq:
            n = int(sr * dur)
            t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
            env = np.sin(np.pi * np.linspace(0.0, 1.0, n, dtype=np.float32))
            parts.append(np.sin(2.0 * np.pi * freq * t) * env * 0.25 * min(1.5, sfx_gain))
        wave_data = np.concatenate(parts)
        try:
            import sounddevice as sd
            dev_idx = _resolve_sd_output_device(out_dev)
            sd.play(wave_data, sr, device=dev_idx, blocking=True)
        except Exception as exc:
            _log_voice(f"play_sfx error (kind={kind}, dev={out_dev!r}): {exc}")

    threading.Thread(target=_worker, daemon=True).start()


def _find_fear_sfx(kind="scream"):
    """Ищет короткий сэмпл вскрика/вздоха в assets/sfx/ (сначала рядом с .exe, затем в bundle)."""
    names = (
        f"{kind}.wav", f"{kind}.mp3", f"{kind}.ogg",
        "gasp.wav", "gasp.mp3", "scream.wav", "scream.mp3",
    )
    for root in (BASE_DIR, BUNDLE_DIR):
        sfx_dir = root / "assets" / "sfx"
        if not sfx_dir.exists():
            continue
        for name in names:
            p = sfx_dir / name
            if p.exists() and p.stat().st_size > 200:
                return p
    return None


def play_scream_or_gasp(profile_name=None, kind="gasp", fallback_text="А-а!", on_done=None):
    """Проигрывает короткий сэмпл страха (если есть в assets/sfx/) или мгновенный возглас через TTS с уважением barge-in."""
    global _speech_gen, _current_player
    sfx_path = _find_fear_sfx(kind)
    if not sfx_path:
        speak(
            fallback_text,
            blocking=False,
            on_done=on_done,
            voice_profile=profile_name or _active_voice_profile,
            interrupt=True,
        )
        return "tts"

    def _play_asset():
        global _speech_gen, _current_player
        stop_speaking()
        with _speech_lock:
            _speech_gen += 1
            my_gen = _speech_gen
        _speaking_event.set()
        audio_cfg = get_audio_config()
        out_dev = audio_cfg.get("output_device", "auto")
        sfx_gain = float(audio_cfg.get("sfx_gain", 0.6))
        try:
            if IS_WINDOWS:
                if str(sfx_path).lower().endswith(".wav"):
                    _win_play_wav(str(sfx_path), output_device=out_dev)
                else:
                    _win_play_mp3(str(sfx_path), output_device=out_dev)
            else:
                cmd = ["pw-play"]
                if str(out_dev).lower() not in ("", "auto", "default"):
                    cmd += ["--target", str(out_dev)]
                cmd.append(str(sfx_path))
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with _speech_lock:
                    _current_player = proc
                proc.wait()
        except Exception as exc:
            _log_voice(f"Fear SFX error: {exc}")
        finally:
            if my_gen == _speech_gen:
                _last_speech_end_ts = time.time()
                _speaking_event.clear()
                if on_done:
                    try:
                        on_done()
                    except Exception:
                        pass

    threading.Thread(target=_play_asset, daemon=True).start()
    return f"sfx:{sfx_path.name}"


def _synthesize_fish_audio(text, out_path, profile):
    """Синтез речи через Fish Audio API (https://api.fish.audio/v1/tts) в WAV с авто-откатом на Silero при ошибке."""
    global _fish_cooldown_until
    fish_cfg = profile.get("_fish_audio") or {}
    primary = profile.get("_primary_engine", "silero")
    enabled = bool(fish_cfg.get("enabled")) or (primary == "fish")
    api_key = str(fish_cfg.get("api_key") or os.environ.get("FISH_API_KEY") or "").strip()
    if not enabled or not api_key:
        return False
    if time.time() < _fish_cooldown_until:
        return False
    try:
        import requests
    except Exception:
        return False

    model = str(fish_cfg.get("model") or "s3-pro-free").strip()
    ref_id = str(profile.get("fish_reference_id") or fish_cfg.get("reference_id") or "").strip()
    timeout_sec = float(fish_cfg.get("timeout_sec") or 12.0)
    payload = {
        "text": str(text),
        "format": "wav",
    }
    if ref_id:
        payload["reference_id"] = ref_id
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "model": model,
    }
    try:
        resp = requests.post("https://api.fish.audio/v1/tts", headers=headers, json=payload, timeout=timeout_sec)
        if resp.status_code == 200 and resp.content and len(resp.content) > 500:
            Path(out_path).write_bytes(resp.content)
            return True
        if resp.status_code in (401, 402, 403, 429):
            _fish_cooldown_until = time.time() + 60.0
        _log_voice(f"Fish Audio HTTP {resp.status_code}: {resp.text[:160]}")
        return False
    except Exception as exc:
        _fish_cooldown_until = time.time() + 20.0
        _log_voice(f"Fish Audio error: {type(exc).__name__}: {exc}")
        return False


def _synthesize_f5_tts(text, out_path, profile):
    """Опциональный слот под выразительный движок клонирования речи (F5-TTS) без жёсткого требования при старте."""
    import importlib.util
    if importlib.util.find_spec("f5_tts") is None:
        return False
    ref_audio = str(profile.get("f5_ref_audio", "")).strip()
    if not ref_audio or not Path(ref_audio).exists():
        return False
    try:
        from f5_tts.api import F5TTS  # type: ignore
        tts = F5TTS()
        tts.infer(ref_file=ref_audio, ref_text="", gen_text=text, file_wave=str(out_path))
        return os.path.exists(out_path) and os.path.getsize(out_path) > 100
    except Exception as exc:
        _log_voice(f"F5-TTS slot warning: {exc}")
        return False


def preload_common_phrases(profile_name=None):
    """Предзагружает частые короткие фразы в кэш (не более 1 потока и 1 раза на профиль)."""
    prof = get_voice_profile_cfg(profile_name)
    pid = prof.get("_profile_id", "mirel")
    with _PRELOAD_LOCK:
        if pid in _PRELOADED_PROFILES:
            return
        _PRELOADED_PROFILES.add(pid)

    def _bg():
        _PHRASE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for phrase in COMMON_PRELOAD_PHRASES:
            key = (pid, phrase)
            with _PHRASE_CACHE_LOCK:
                if key in _PHRASE_CACHE and _PHRASE_CACHE[key].exists():
                    continue
            safe_name = re.sub(r"[^a-zA-Z0-9]+", "_", f"{pid}_{len(phrase)}_{abs(hash(phrase)) % 100000}")
            out_mp3 = _PHRASE_CACHE_DIR / f"{safe_name}.mp3"
            if not out_mp3.exists():
                try:
                    asyncio.run(
                        asyncio.wait_for(
                            _synthesize_edge(
                                phrase,
                                str(out_mp3),
                                prof.get("edge_voice", DEFAULT_EDGE_VOICE),
                                rate=prof.get("rate", "+0%"),
                                pitch=prof.get("pitch", "+0Hz"),
                            ),
                            timeout=6.0,
                        )
                    )
                except Exception:
                    out_mp3.unlink(missing_ok=True)
            if out_mp3.exists() and out_mp3.stat().st_size > 400:
                with _PHRASE_CACHE_LOCK:
                    _PHRASE_CACHE[key] = out_mp3

    threading.Thread(target=_bg, daemon=True).start()


def _play_single_utterance(spoken, profile, my_gen):
    """Синтезирует и полностью проигрывает одну завершённую фразу с маршрутизацией движков."""
    synthesized = False
    audio_path = None
    is_cached_file = False
    used_engine = None
    used_voice_label = None

    pid = profile.get("_profile_id", "mirel")
    primary = profile.get("_primary_engine", "edge")
    out_dev = profile.get("_output_device", "auto")
    edge_voice = profile.get("edge_voice", DEFAULT_EDGE_VOICE)
    edge_rate = profile.get("rate", "+0%")
    edge_pitch = profile.get("pitch", "+0Hz")
    silero_speaker = profile.get("silero_speaker", SILERO_SPEAKER)
    sapi_rate = profile.get("sapi_rate", 0)
    length_scale = float(profile.get("piper_length_scale", 1.0))

    # Проверяем кэш частых фраз для мгновенного отклика
    with _PHRASE_CACHE_LOCK:
        cached = _PHRASE_CACHE.get((pid, spoken))
    if cached and cached.exists() and cached.stat().st_size > 400:
        audio_path = str(cached)
        is_cached_file = True
        synthesized = True
        used_engine = "edge-cache"
        used_voice_label = edge_voice

    # Порядок попыток только среди живых движков (без молчаливого отката на espeak/pyttsx3/SAPI/робота)
    allow_robotic = bool(profile.get("_allow_robotic_fallback", False))
    fish_cfg = profile.get("_fish_audio") or {}
    fish_active = bool(fish_cfg.get("enabled") and (str(fish_cfg.get("api_key", "")).strip() or os.environ.get("FISH_API_KEY", "").strip()))
    base_order = ["f5_tts", "fish", "edge", "silero"]
    if allow_robotic:
        base_order += ["piper", "sapi"]
    elif primary in ("piper", "sapi"):
        base_order = [primary] + base_order
    if fish_active and primary not in ("fish", "f5_tts"):
        order = ["fish"] + [e for e in base_order if e != "fish"]
    else:
        order = ([primary] if primary in base_order else []) + [e for e in base_order if e != primary]

    synth_t0 = time.perf_counter()
    try:
        for eng in ([] if synthesized else order):
            if my_gen != _speech_gen:
                return
            if eng == "fish":
                audio_path = _make_tts_temp_path(".wav", tag="fish")
                if _synthesize_fish_audio(spoken, audio_path, profile):
                    _apply_voice_profile_wav(audio_path, dict(profile, resample_speed=1.0))
                    synthesized = True
                    used_engine = "fish"
                    used_voice_label = str((profile.get("_fish_audio") or {}).get("model") or "s3-pro-free")
                    break
            elif eng == "f5_tts":
                audio_path = _make_tts_temp_path(".wav", tag="f5")
                if _synthesize_f5_tts(spoken, audio_path, profile):
                    _apply_voice_profile_wav(audio_path, dict(profile, resample_speed=1.0))
                    synthesized = True
                    used_engine = "f5_tts"
                    used_voice_label = "reference"
                    break
            elif eng == "piper":
                if not allow_robotic and primary != "piper":
                    _log_voice("Piper skipped (allow_robotic_fallback=False)")
                    continue
                if not PIPER_MODEL_PATH.exists():
                    _log_voice(f"Piper skipped (missing {PIPER_MODEL_PATH})")
                    continue
                audio_path = _make_tts_temp_path(".wav", tag="piper")
                try:
                    piper_voice = _get_piper()
                    if my_gen != _speech_gen:
                        return
                    syn_cfg = None
                    try:
                        from piper.config import SynthesisConfig
                        syn_cfg = SynthesisConfig(length_scale=length_scale)
                    except Exception:
                        syn_cfg = None
                    with wave.open(audio_path, "wb") as wf:
                        if hasattr(piper_voice, "synthesize_wav"):
                            if syn_cfg is not None:
                                try:
                                    piper_voice.synthesize_wav(spoken, wf, syn_config=syn_cfg)
                                except TypeError:
                                    piper_voice.synthesize_wav(spoken, wf)
                            else:
                                piper_voice.synthesize_wav(spoken, wf)
                        else:
                            piper_voice.synthesize(spoken, wf)
                    if os.path.exists(audio_path) and os.path.getsize(audio_path) > 100:
                        _apply_voice_profile_wav(audio_path, profile)
                        synthesized = True
                        used_engine = "piper"
                        used_voice_label = PIPER_MODEL_PATH.name
                        break
                    _log_voice(f"Piper produced empty wav: {audio_path}")
                except Exception as exc:
                    _log_voice(f"Piper error ({PIPER_MODEL_PATH}): {type(exc).__name__}: {exc or repr(exc)}")

            elif eng == "silero":
                if not SILERO_MODEL_PATH.exists():
                    _log_voice(f"Silero skipped: model missing ({SILERO_MODEL_PATH})")
                    continue
                audio_path = _make_tts_temp_path(".wav", tag="silero")
                try:
                    _save_silero_wav(spoken, audio_path, speaker=silero_speaker, mood=profile.get("_mood", "idle"))
                    if os.path.exists(audio_path) and os.path.getsize(audio_path) > 100:
                        sil_prof = dict(profile, resample_speed=1.0)
                        _apply_voice_profile_wav(audio_path, sil_prof)
                        synthesized = True
                        used_engine = "silero"
                        used_voice_label = silero_speaker
                        break
                    _log_voice(f"Silero produced empty wav: {audio_path}")
                except Exception as exc:
                    _log_voice(f"Silero error: {type(exc).__name__}: {exc or repr(exc)}")

            elif eng == "edge":
                audio_path = _make_tts_temp_path(".mp3", tag="edge")
                try:
                    asyncio.run(
                        asyncio.wait_for(
                            _synthesize_edge(spoken, audio_path, edge_voice, rate=edge_rate, pitch=edge_pitch),
                            timeout=8.0,
                        )
                    )
                    if os.path.exists(audio_path) and os.path.getsize(audio_path) > 500:
                        synthesized = True
                        used_engine = "edge"
                        used_voice_label = edge_voice
                        break
                except Exception as exc:
                    _log_voice(f"Edge TTS error: {type(exc).__name__}: {exc or repr(exc)}")

            elif eng == "sapi":
                if allow_robotic and IS_WINDOWS:
                    _log_voice(f"Speaking via engine=sapi fallback=True profile={pid} device=default")
                    _win_sapi_speak(spoken, rate=sapi_rate)
                else:
                    _log_voice("SAPI fallback blocked (allow_robotic_fallback=False)")
                return

        if my_gen != _speech_gen:
            return
        if not synthesized or not audio_path:
            _log_voice(
                f"ERROR: TTS synthesis failed for primary={primary} (tried={order}); "
                "refusing silent robotic fallback."
            )
            return

        synth_ms = (time.perf_counter() - synth_t0) * 1000.0
        used_fallback = (used_engine != primary and used_engine != "edge-cache")
        envelope, duration_ms = _compute_wav_envelope(audio_path) if audio_path.endswith(".wav") else ([], 0)
        offset_ms = int(profile.get("_lip_sync_offset_ms", 0) or 0)
        synth_done_t = time.perf_counter()
        _log_voice(
            f"tts_synth_done tts_engine={used_engine} primary={primary} fallback={used_fallback} "
            f"synth_ms={synth_ms:.0f} duration_ms={duration_ms} env_frames={len(envelope)} voice={used_voice_label} profile={pid} device={out_dev}"
        )

        def _notify_audio_started():
            if my_gen != _speech_gen:
                return
            play_t = time.perf_counter()
            delta_ms = (play_t - synth_done_t) * 1000.0
            _log_voice(
                f"audio_play_start tts_engine={used_engine} delta_from_synth_ms={delta_ms:.1f} offset_ms={offset_ms}"
            )
            _emit_speech_event(
                "play_start",
                engine=used_engine,
                duration_ms=duration_ms,
                envelope=envelope,
                offset_ms=offset_ms,
                step_ms=50,
            )
            _log_voice(
                f"lip_sync_start engine={used_engine} offset_ms={offset_ms} duration_ms={duration_ms}"
            )

        if IS_WINDOWS:
            play_t0 = time.perf_counter()
            win_ok = False
            try:
                _notify_audio_started()
                if audio_path.endswith(".wav"):
                    win_ok = bool(_win_play_wav(audio_path, output_device=out_dev))
                else:
                    win_ok = bool(_win_play_mp3(audio_path, output_device=out_dev))
                win_play_ms = int((time.perf_counter() - play_t0) * 1000)
                if win_ok:
                    _log_voice(
                        f"win_playback_done engine={used_engine} voice={used_voice_label} "
                        f"device={out_dev!r} file={audio_path} play_ms={win_play_ms}"
                    )
                else:
                    _log_voice(
                        f"ERROR: Windows playback failed engine={used_engine} voice={used_voice_label} "
                        f"device={out_dev!r} file={audio_path} play_ms={win_play_ms}"
                    )
            except Exception as exc:
                _log_voice(f"Windows playback exception (engine={used_engine}, dev={out_dev!r}, file={audio_path}): {exc}")
            finally:
                _emit_speech_event("play_end", immediate=not win_ok)
            return

        _linux_play_audio(audio_path, output_device=out_dev, my_gen=my_gen, on_start=_notify_audio_started)
        _emit_speech_event("play_end", immediate=False)
    except Exception as exc:
        _log_voice(f"speak error (engine={used_engine}, file={audio_path}): {type(exc).__name__}: {exc}")
    finally:
        if audio_path and not is_cached_file:
            _safe_remove_file(audio_path)


def _speech_dispatcher_loop():
    """Последовательно озвучивает все фразы из очереди без обрыва предыдущей речи."""
    global _last_speech_end_ts, _current_utterance, _last_utterance
    while True:
        with _queue_lock:
            while not _speech_queue:
                _queue_cv.wait()
            spoken, profile, my_gen, on_done, done_evt, norm_key = _speech_queue.popleft()
            if my_gen != _speech_gen:
                if not _speech_queue:
                    _speaking_event.clear()
                if done_evt:
                    done_evt.set()
                continue
            pid = profile.get("_profile_id", "mirel")
            _current_utterance = (norm_key, pid, done_evt)
            _speaking_event.set()

        try:
            _play_single_utterance(spoken, profile, my_gen)
        finally:
            with _queue_lock:
                _current_utterance = None
                if my_gen == _speech_gen:
                    _last_utterance = (norm_key, pid, time.time())
                queue_empty = len(_speech_queue) == 0
                if queue_empty and my_gen == _speech_gen:
                    _last_speech_end_ts = time.time()
                    _speaking_event.clear()
            if done_evt:
                done_evt.set()
            if on_done and my_gen == _speech_gen and queue_empty:
                try:
                    on_done()
                except Exception:
                    pass


def _ensure_speech_worker():
    global _speech_worker_started
    with _queue_lock:
        if not _speech_worker_started:
            _speech_worker_started = True
            threading.Thread(target=_speech_dispatcher_loop, daemon=True).start()


def speak(text, voice=DEFAULT_EDGE_VOICE, blocking=False, on_done=None, voice_profile=None, interrupt=True, mood=None):
    """Озвучивает текст в фоне или в очереди с защитой от дублирования одинаковых реплик."""
    spoken = clean_for_speech(text)
    if not spoken:
        if on_done and not is_speaking():
            on_done()
        return

    _ensure_speech_worker()
    profile = get_voice_profile_cfg(voice_profile)
    if mood:
        profile["_mood"] = str(mood).strip().lower()
    if voice != DEFAULT_EDGE_VOICE and "edge_voice" not in profile:
        profile["edge_voice"] = voice
    pid = profile.get("_profile_id", "mirel")
    norm_key = _speech_dedup_key(spoken)

    # Проверяем дубликат среди текущей играющей реплики, очереди и только что завершившейся фразы
    wait_existing_evt = None
    matched_dup = False
    with _queue_lock:
        my_gen = _speech_gen
        for q_spoken, q_prof, q_gen, _, q_evt, q_key in _speech_queue:
            if q_gen == my_gen and q_prof.get("_profile_id") == pid and (q_key == norm_key or q_spoken == spoken):
                _log_voice(f"tts_dedup skipped duplicate (queued) profile={pid} text={spoken!r}")
                wait_existing_evt = q_evt
                matched_dup = True
                break
        if not matched_dup:
            if _current_utterance is not None and _current_utterance[0] == norm_key and _current_utterance[1] == pid:
                _log_voice(f"tts_dedup skipped duplicate (playing) profile={pid} text={spoken!r}")
                wait_existing_evt = _current_utterance[2]
                matched_dup = True
            elif _last_utterance[0] == norm_key and _last_utterance[1] == pid and (time.time() - _last_utterance[2]) < _TTS_DEDUP_WINDOW_SEC:
                _log_voice(f"tts_dedup skipped duplicate (recent) profile={pid} text={spoken!r}")
                matched_dup = True
    if matched_dup:
        if blocking and wait_existing_evt is not None:
            wait_existing_evt.wait(timeout=15.0)
        elif on_done and not is_speaking():
            on_done()
        return

    if interrupt:
        stop_speaking()

    done_evt = threading.Event()
    with _queue_lock:
        _speaking_event.set()
        my_gen = _speech_gen
        if any(q_gen == my_gen and q_prof.get("_profile_id") == pid and (q_key == norm_key or q_spoken == spoken) for q_spoken, q_prof, q_gen, _, _, q_key in _speech_queue):
            _log_voice(f"tts_dedup skipped duplicate (raced) profile={pid} text={spoken!r}")
            return
        _speech_queue.append((spoken, profile, my_gen, on_done, done_evt, norm_key))
        _queue_cv.notify_all()

    if blocking and done_evt is not None:
        done_evt.wait()


def _get_whisper():
    """Загружает модель Whisper один раз и переиспользует."""
    global _whisper_instance
    if _whisper_instance is None:
        from faster_whisper import WhisperModel

        _log_voice(f"Loading Whisper model={WHISPER_MODEL} compute=int8 threads=8")
        _whisper_instance = WhisperModel(
            WHISPER_MODEL,
            device="cpu",
            compute_type="int8",
            cpu_threads=8,
        )
    return _whisper_instance


def prepare_audio_float32(pcm_or_float):
    """Нормализует тихую речь, но отсекает тишину/дыхание/шипение, чтобы Whisper не галлюцинировал."""
    audio = np.asarray(pcm_or_float, dtype=np.float32)
    if audio.size == 0:
        return np.array([], dtype=np.float32)
    rms = float(np.sqrt(np.mean(audio * audio)))
    peak = float(np.max(np.abs(audio)))
    if rms < 0.004 or peak < 0.018:
        return np.array([], dtype=np.float32)
    if peak < 0.7:
        gain = min(6.0, 0.85 / peak)
        audio = np.clip(audio * gain, -1.0, 1.0)
    return audio


def _load_wav_float32(wav_path):
    """Читает 16-bit mono WAV через встроенный модуль wave и безопасно нормализует."""
    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return prepare_audio_float32(audio)


def is_hallucination(text):
    """Отсекает мусор вроде 'Пррррррррр...' и стандартные заглушки тишины Whisper."""
    t = text.strip()
    if not t:
        return True
    alnum = [ch for ch in t if ch.isalnum()]
    if len(alnum) < 2:
        return True
    low = t.lower()
    if re.search(r"(.)\1{5,}", low):
        return True
    if any(bad in low for bad in HALLUCINATION_PHRASES) and len(low) < 40:
        return True
    return False


_LAST_VAD_DIAG = {
    "rms": 0.0,
    "peak": 0.0,
    "thresh": 0.0,
    "noise_floor": 0.0,
    "dur_sec": 0.0,
    "source": "",
    "raw_text": "",
}


def get_last_vad_diag():
    """Возвращает диагностику последнего распознанного/отброшенного аудио-чанка."""
    return dict(_LAST_VAD_DIAG)


def transcribe_audio(audio):
    """Распознаёт русскую речь из float32-массива и фильтрует галлюцинации."""
    audio = prepare_audio_float32(audio)
    if audio.size < 3200:
        _LAST_VAD_DIAG["raw_text"] = ""
        return ""
    model = _get_whisper()
    segments, _ = model.transcribe(
        audio,
        language="ru",
        beam_size=4,
        best_of=2,
        temperature=0.0,
        no_speech_threshold=0.55,
        repetition_penalty=1.15,
        no_repeat_ngram_size=3,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 300},
        initial_prompt=WHISPER_PROMPT,
        condition_on_previous_text=False,
    )
    kept = []
    for seg in segments:
        if getattr(seg, "no_speech_prob", 0.0) > 0.65:
            continue
        if getattr(seg, "compression_ratio", 0.0) > 2.4:
            continue
        kept.append(seg.text.strip())
    text = " ".join(kept).strip()
    _LAST_VAD_DIAG["raw_text"] = text
    _log_voice(
        f"stt_chunk_diag source={_LAST_VAD_DIAG.get('source', '')} dur={_LAST_VAD_DIAG.get('dur_sec', 0.0):.2f}s "
        f"rms={_LAST_VAD_DIAG.get('rms', 0.0):.4f} peak={_LAST_VAD_DIAG.get('peak', 0.0):.4f} "
        f"thresh={_LAST_VAD_DIAG.get('thresh', 0.0):.4f} floor={_LAST_VAD_DIAG.get('noise_floor', 0.0):.4f} "
        f"raw_text={text!r}"
    )
    return "" if is_hallucination(text) else text


def stream_utterance(
    stop_event,
    silence_sec=0.9,
    max_sec=14.0,
    min_speech_sec=0.45,
    echo_guard_sec=0.5,
    base_threshold=0.0095,
    barge_in_threshold=0.042,
    barge_in_consecutive_chunks=4,
    barge_in_cooldown_sec=0.8,
    pre_roll_chunks=6,
    barge_in=False,
    on_barge_in=None,
    input_device=None,
    log_open=False,
):
    """
    Потоковое слушание микрофона с автоопределением конца фразы (VAD):
    - явно выбирает input_device (или реальный PipeWire default source без .monitor);
    - держит адаптивный порог без залипания от случайного всплеска при калибровке;
    - антидребезг barge-in (нужна серия устойчивых кадров + cooldown);
    - логирует в mirel.log выбранное устройство, sample rate, срабатывание VAD/RMS и отсутствие фреймов.
    """
    global _last_barge_in_ts
    sample_rate = 16000
    chunk_samples = 1600
    chunk_bytes = chunk_samples * 2
    silence_chunks_limit = max(6, int(round(silence_sec / 0.1)))
    min_chunks = max(3, int(round(min_speech_sec / 0.1)))
    max_chunks = int(max_sec / 0.1)

    audio_cfg = get_audio_config()
    chosen_input = input_device or audio_cfg.get("input_device", "auto")
    try:
        from adapters.audio import resolve_input_source
        resolved_source = resolve_input_source(chosen_input)
    except Exception:
        resolved_source = str(chosen_input or "default")

    pre_roll = collections.deque(maxlen=max(4, int(pre_roll_chunks)))
    speech_chunks = []
    speech_started = False
    consecutive_loud = 0
    silence_chunks = 0
    calib = []
    zero_chunks = 0
    zero_warned = False
    total_chunks = 0
    last_debounce_log_ts = 0.0

    if log_open:
        _log_voice(
            f"mic stream config: source={resolved_source} rate={sample_rate}Hz ch=1 "
            f"base_thresh={base_threshold:.4f} barge_thresh={barge_in_threshold:.4f} "
            f"barge_chunks={int(barge_in_consecutive_chunks)} cooldown={float(barge_in_cooldown_sec):.2f}s"
        )

    def _process_chunk(pcm_int16):
        nonlocal speech_started, consecutive_loud, silence_chunks, zero_chunks, zero_warned, total_chunks, last_debounce_log_ts
        global _last_barge_in_ts
        total_chunks += 1
        f32 = pcm_int16.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(f32 * f32)))

        if rms < 1e-6:
            zero_chunks += 1
            if (zero_chunks == 25 and not zero_warned) or (zero_chunks > 25 and zero_chunks % 250 == 0):
                zero_warned = True
                _log_voice(
                    f"WARNING: mic '{resolved_source}' sends zero/muted PCM frames "
                    f"(reason=zero_muted_pcm count={zero_chunks})"
                )
        else:
            zero_chunks = 0

        if len(calib) < 4 and not speech_started:
            calib.append(rms)
            pre_roll.append(f32)
            return None

        # Берём нижний квантиль калибровки и ограничиваем, чтобы короткий шум не задрал порог навечно
        noise_floor = float(np.percentile(calib, 25)) if calib else 0.001
        thresh = max(float(base_threshold), min(0.025, noise_floor * 2.8))
        now = time.time()
        currently_speaking = is_speaking()
        in_echo_tail = (not currently_speaking) and ((now - _last_speech_end_ts) < float(echo_guard_sec))
        protected = currently_speaking or in_echo_tail
        start_thresh = max(float(barge_in_threshold), thresh * 2.2) if (barge_in and protected) else thresh
        needed_chunks = max(3, int(barge_in_consecutive_chunks)) if (barge_in and protected) else 2

        if not speech_started:
            pre_roll.append(f32)
            if protected and not barge_in:
                consecutive_loud = 0
                return None
            if protected and (now - _last_barge_in_ts) < float(barge_in_cooldown_sec):
                if rms > start_thresh and (now - last_debounce_log_ts) > 1.5:
                    last_debounce_log_ts = now
                    _log_voice(f"mic reason=barge_in_cooldown rms={rms:.4f} thresh={start_thresh:.4f}")
                consecutive_loud = 0
                return None
            if rms > start_thresh:
                consecutive_loud += 1
                if consecutive_loud >= needed_chunks:
                    if barge_in and currently_speaking:
                        _last_barge_in_ts = now
                        _log_voice(
                            f"barge_in triggered chunks={consecutive_loud} rms={rms:.4f} "
                            f"thresh={start_thresh:.4f} source={resolved_source}"
                        )
                        stop_speaking()
                        if on_barge_in is not None:
                            try:
                                on_barge_in()
                            except Exception:
                                pass
                    elif in_echo_tail:
                        if (now - last_debounce_log_ts) > 1.5:
                            last_debounce_log_ts = now
                            _log_voice(f"mic reason=barge_in_echo_guard rms={rms:.4f} thresh={start_thresh:.4f}")
                        consecutive_loud = 0
                        return None
                    else:
                        _log_voice(f"mic VAD trigger rms={rms:.4f} thresh={start_thresh:.4f} floor={noise_floor:.4f}")
                    speech_started = True
                    speech_chunks.extend(pre_roll)
                    silence_chunks = 0
            else:
                if protected and 0 < consecutive_loud < needed_chunks and (now - last_debounce_log_ts) > 1.5:
                    last_debounce_log_ts = now
                    _log_voice(
                        f"mic reason=barge_in_debounced chunks={consecutive_loud}/{needed_chunks} "
                        f"rms={rms:.4f} thresh={start_thresh:.4f}"
                    )
                consecutive_loud = 0
        else:
            speech_chunks.append(f32)
            if rms > thresh * 0.72:
                silence_chunks = 0
            else:
                silence_chunks += 1
            if silence_chunks >= silence_chunks_limit or len(speech_chunks) >= max_chunks:
                return "done"
        return None

    if IS_WINDOWS:
        import sounddevice as sd

        with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", blocksize=chunk_samples) as stream:
            while not stop_event.is_set() and (barge_in or not is_speaking()):
                data, _ = stream.read(chunk_samples)
                if _process_chunk(data[:, 0]) == "done":
                    break
    else:
        pw_cmd = [
            "pw-record",
            "--raw",
            "--rate", str(sample_rate),
            "--channels", "1",
            "--format", "s16",
        ]
        if resolved_source and resolved_source not in ("auto", "default"):
            pw_cmd += ["--target", resolved_source]
        pw_cmd.append("-")
        proc = subprocess.Popen(
            pw_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            while not stop_event.is_set() and (barge_in or not is_speaking()):
                raw = proc.stdout.read(chunk_bytes)
                if not raw or len(raw) < chunk_bytes:
                    err_txt = ""
                    try:
                        err_txt = proc.stderr.read().decode("utf-8", errors="replace").strip() if proc.stderr else ""
                    except Exception:
                        pass
                    _log_voice(
                        f"WARNING: pw-record stopped/no frames (source={resolved_source}, got={len(raw) if raw else 0}B, rc={proc.poll()}, err={err_txt!r})"
                    )
                    break
                pcm = np.frombuffer(raw, dtype=np.int16)
                if _process_chunk(pcm) == "done":
                    break
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()

    if total_chunks == 0 and not stop_event.is_set():
        _log_voice(f"mic reason=no_frames source={resolved_source}")
    if not speech_started or len(speech_chunks) < min_chunks:
        dur = len(speech_chunks) * 0.1
        if speech_started and dur > 0:
            _log_voice(f"mic reason=too_short dur={dur:.2f}s min={min_speech_sec:.2f}s")
        return np.array([], dtype=np.float32)
    out_arr = np.concatenate(speech_chunks)
    _LAST_VAD_DIAG.update({
        "rms": round(float(np.sqrt(np.mean(out_arr * out_arr))), 5) if out_arr.size else 0.0,
        "peak": round(float(np.max(np.abs(out_arr))), 5) if out_arr.size else 0.0,
        "thresh": round(float(max(float(base_threshold), min(0.025, (float(np.percentile(calib, 25)) if calib else 0.001) * 2.8))), 5),
        "noise_floor": round(float(np.percentile(calib, 25)) if calib else 0.001, 5),
        "dur_sec": round(float(out_arr.size / float(sample_rate)), 2),
        "source": str(resolved_source),
    })
    return out_arr


def record_until_enter(wav_path):
    """Записывает микрофон (Linux: pw-record; Windows: sounddevice) до нажатия Enter."""
    if IS_WINDOWS:
        import sounddevice as sd

        frames = []
        stop_event = threading.Event()

        def _rec():
            with sd.InputStream(samplerate=16000, channels=1, dtype="int16") as stream:
                while not stop_event.is_set():
                    data, _ = stream.read(1600)
                    frames.append(data.copy())

        t = threading.Thread(target=_rec, daemon=True)
        t.start()
        print("🎙️  Говори... (нажми Enter, когда закончишь)")
        try:
            input()
        finally:
            stop_event.set()
            t.join(timeout=2)

        if frames:
            pcm = np.concatenate(frames, axis=0)
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm.tobytes())
        return

    proc = subprocess.Popen(
        [
            "pw-record",
            "--rate", "16000",
            "--channels", "1",
            "--format", "s16",
            str(wav_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print("🎙️  Говори... (нажми Enter, когда закончишь)")
    try:
        input()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


def get_system_monitor_source():
    """Возвращает .monitor текущего устройства вывода звука (чтобы слушать звук с ПК)."""
    try:
        res = subprocess.run(
            ["pactl", "get-default-sink"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        sink = res.stdout.strip()
        if res.returncode == 0 and sink:
            return f"{sink}.monitor"
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        from adapters.audio import get_default_output_name
        out = get_default_output_name()
        if out and out != "default":
            return f"{out}.monitor"
    except Exception:
        pass
    return None


def listen_system_audio(seconds=6):
    """Записывает системный звук (Linux: PipeWire .monitor; поддерживает русский и английский)."""
    if IS_WINDOWS:
        return ""
    monitor = get_system_monitor_source()
    if not monitor:
        _log_voice("system_audio: no PipeWire monitor sink found")
        return ""

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = Path(tmp.name)

    proc = None
    try:
        proc = subprocess.Popen(
            [
                "pw-record",
                "--target", monitor,
                "--rate", "16000",
                "--channels", "1",
                "--format", "s16",
                str(wav_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(max(1, float(seconds)))
    except Exception as exc:
        _log_voice(f"system_audio capture error: {exc}")
        return ""
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

    try:
        if not wav_path.exists() or wav_path.stat().st_size < 1000:
            return ""
        audio = _load_wav_float32(wav_path)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if audio.size == 0 or peak < 0.005:
            _log_voice(f"system_audio: quiet/empty monitor={monitor} peak={peak:.4f}")
            return ""

        model = _get_whisper()
        segments, _ = model.transcribe(
            audio,
            language=None,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 350},
            condition_on_previous_text=False,
        )
        heard = " ".join(seg.text.strip() for seg in segments).strip()
        _log_voice(f"system_audio monitor={monitor} peak={peak:.4f} text={heard!r}")
        return heard
    except Exception as exc:
        _log_voice(f"system_audio transcribe error: {exc}")
        return ""
    finally:
        wav_path.unlink(missing_ok=True)


def listen():
    """Слушает микрофон и возвращает распознанный русский текст."""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = Path(tmp.name)

    try:
        record_until_enter(wav_path)
        if not wav_path.exists() or wav_path.stat().st_size < 1000:
            return ""

        audio = _load_wav_float32(wav_path)
        if audio.size == 0:
            return ""

        model = _get_whisper()
        print("🧠 Распознаю речь...", end="\r", flush=True)
        t0 = time.time()
        segments, _ = model.transcribe(
            audio,
            language="ru",
            beam_size=1,
            best_of=1,
            temperature=0.0,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 350},
            initial_prompt=WHISPER_PROMPT,
            condition_on_previous_text=False,
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        dt = time.time() - t0
        print(f"   (распознано за {dt:.1f}с)          ")
        return text
    except Exception as exc:
        print(f"(ошибка микрофона: {exc})")
        return ""
    finally:
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass
