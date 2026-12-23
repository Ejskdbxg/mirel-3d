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
import wave
from pathlib import Path

import numpy as np

IS_WINDOWS = sys.platform == "win32"

SILERO_MODEL_PATH = Path(__file__).parent / "voices" / "v4_ru.pt"
SILERO_SPEAKER = "xenia"  # "xenia", "kseniya" или "baya"
SILERO_SAMPLE_RATE = 48000

PIPER_MODEL_PATH = Path(__file__).parent / "voices" / "ru_RU-irina-medium.onnx"
DEFAULT_EDGE_VOICE = "ru-RU-SvetlanaNeural"

WHISPER_MODEL = "small"
WHISPER_PROMPT = (
    "Слобожанск, Мирель, громкость, музыка, спотифай, дискорд, телеграм, "
    "погода, таймер, скриншот, режим игры."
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
_speaking_event = threading.Event()


def is_speaking():
    """Возвращает True, пока Мирель прямо сейчас произносит фразу."""
    return _speaking_event.is_set()


def stop_speaking():
    """Прерывает текущую озвучку, если Мирель ещё говорит."""
    global _current_player, _speech_gen
    _speech_gen += 1
    _speaking_event.clear()
    proc = _current_player
    if proc is not None and proc.poll() is None:
        proc.terminate()
    _current_player = None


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
    text = re.sub(r"\[(?:blush|angry|pose|wink|wave|happy|yawn|reach|smile)\]", "", text, flags=re.IGNORECASE)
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


def _save_silero_wav(text, out_path, speaker=SILERO_SPEAKER):
    model = _get_silero()
    audio = model.apply_tts(
        text=text,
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


async def _synthesize_edge(text, out_path, voice):
    import edge_tts

    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)


def _win_play_mp3(mp3_path):
    """Проигрывает MP3 на Windows встроенным winmm.dll (без mpv)."""
    import ctypes

    winmm = ctypes.windll.winmm
    alias = f"mirel_tts_{int(time.time() * 1000) % 100000}"
    path_escaped = str(mp3_path).replace('"', '')
    winmm.mciSendStringW(f'open "{path_escaped}" type mpegvideo alias {alias}', None, 0, None)
    try:
        winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
    finally:
        winmm.mciSendStringW(f"close {alias}", None, 0, None)


def _win_sapi_speak(text):
    """Запасная офлайн-озвучка Windows через встроенный System.Speech (если Piper/Edge не сработали)."""
    safe_text = text.replace("'", "''").replace('"', ' ')
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        "foreach($v in $s.GetInstalledVoices()){"
        "  if($v.VoiceInfo.Culture.Name -like 'ru*' -and $v.VoiceInfo.Gender -eq 'Female'){"
        "    $s.SelectVoice($v.VoiceInfo.Name); break"
        "  }"
        "};"
        f"$s.Speak('{safe_text}')"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _speak_worker(spoken, voice, my_gen, on_done=None):
    global _current_player

    synthesized = False
    audio_path = None

    try:
        # 1. Основной голос: мгновенный локальный Piper (0.16с, 100% офлайн)
        if PIPER_MODEL_PATH.exists():
            tmp_wav = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            audio_path = tmp_wav.name
            tmp_wav.close()
            try:
                piper_voice = _get_piper()
                if my_gen != _speech_gen:
                    return
                with wave.open(audio_path, "wb") as wf:
                    piper_voice.synthesize_wav(spoken, wf)
                if os.path.exists(audio_path) and os.path.getsize(audio_path) > 100:
                    synthesized = True
            except Exception as exc:
                print(f"[voice] Piper error: {exc}", file=sys.stderr, flush=True)
                synthesized = False

        # 2. Запасной вариант: Edge TTS (если вдруг нет файла Piper или он упал)
        if not synthesized:
            tmp_edge = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
            audio_path = tmp_edge.name
            tmp_edge.close()
            try:
                asyncio.run(asyncio.wait_for(_synthesize_edge(spoken, audio_path, voice), timeout=5.0))
                if os.path.exists(audio_path) and os.path.getsize(audio_path) > 500:
                    synthesized = True
            except Exception as exc:
                print(f"[voice] Edge TTS error: {exc}", file=sys.stderr, flush=True)
                synthesized = False

        if my_gen != _speech_gen:
            return

        # 3. Если на Windows ни Piper, ни Edge не сработали — встроенный голос Windows (SAPI)
        if not synthesized:
            if IS_WINDOWS:
                _speaking_event.set()
                try:
                    _win_sapi_speak(spoken)
                finally:
                    _speaking_event.clear()
            return

        if IS_WINDOWS:
            _speaking_event.set()
            try:
                if audio_path.endswith(".wav"):
                    import winsound
                    winsound.PlaySound(audio_path, winsound.SND_FILENAME)
                else:
                    _win_play_mp3(audio_path)
            except Exception as exc:
                print(f"[voice] Windows playback error: {exc}", file=sys.stderr, flush=True)
                _win_sapi_speak(spoken)
            finally:
                _speaking_event.clear()
            return

        with _speech_lock:
            if my_gen != _speech_gen:
                return
            player_cmd = (
                ["mpv", "--no-video", "--really-quiet", audio_path]
                if audio_path.endswith(".mp3")
                else ["pw-play", audio_path]
            )
            _current_player = subprocess.Popen(
                player_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            proc = _current_player
            _speaking_event.set()
        proc.wait()
    except Exception as exc:
        print(f"[voice] speak error: {exc}", file=sys.stderr, flush=True)
    finally:
        if my_gen == _speech_gen:
            _speaking_event.clear()
        if audio_path:
            try:
                os.remove(audio_path)
            except OSError:
                pass
        if on_done and my_gen == _speech_gen:
            try:
                on_done()
            except Exception:
                pass


def speak(text, voice=DEFAULT_EDGE_VOICE, blocking=False, on_done=None):
    """Озвучивает текст в фоне, чтобы окно и терминал не зависали."""
    stop_speaking()
    spoken = clean_for_speech(text)
    if not spoken:
        if on_done:
            on_done()
        return

    # Помечаем как "говорю" СРАЗУ (до старта потока и синтеза),
    # чтобы непрерывный микрофон не перебил статус обратно на "Слушаю…"
    _speaking_event.set()
    my_gen = _speech_gen
    if blocking:
        _speak_worker(spoken, voice, my_gen, on_done=on_done)
    else:
        thread = threading.Thread(
            target=_speak_worker,
            args=(spoken, voice, my_gen, on_done),
            daemon=True,
        )
        thread.start()


def _get_whisper():
    """Загружает модель Whisper один раз и переиспользует."""
    global _whisper_instance
    if _whisper_instance is None:
        from faster_whisper import WhisperModel

        print("(загружаю локальный слух Whisper...)")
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
    if rms < 0.008 or peak < 0.03:
        return np.array([], dtype=np.float32)
    if peak < 0.7:
        gain = min(4.0, 0.85 / peak)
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


def transcribe_audio(audio):
    """Распознаёт русскую речь из float32-массива и фильтрует галлюцинации."""
    audio = prepare_audio_float32(audio)
    if audio.size < 4000:
        return ""
    model = _get_whisper()
    segments, _ = model.transcribe(
        audio,
        language="ru",
        beam_size=1,
        best_of=1,
        temperature=0.0,
        no_speech_threshold=0.55,
        repetition_penalty=1.15,
        no_repeat_ngram_size=3,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 350},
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
    return "" if is_hallucination(text) else text


def stream_utterance(stop_event, silence_sec=1.1, max_sec=20.0):
    """
    Потоковое слушание микрофона с автоопределением конца фразы (VAD):
    ждёт начала речи, записывает до 1.1 сек тишины и возвращает готовый float32-аудиофрагмент.
    """
    sample_rate = 16000
    chunk_samples = 1600
    chunk_bytes = chunk_samples * 2
    silence_chunks_limit = max(4, int(silence_sec / 0.1))
    max_chunks = int(max_sec / 0.1)

    pre_roll = collections.deque(maxlen=4)
    speech_chunks = []
    speech_started = False
    consecutive_loud = 0
    silence_chunks = 0
    calib = []

    def _process_chunk(pcm_int16):
        nonlocal speech_started, consecutive_loud, silence_chunks
        f32 = pcm_int16.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(f32 * f32)))

        if len(calib) < 3 and not speech_started:
            calib.append(rms)
            pre_roll.append(f32)
            return None

        noise_floor = float(np.median(calib)) if calib else 0.005
        thresh = max(0.014, min(0.055, noise_floor * 2.6))

        if not speech_started:
            pre_roll.append(f32)
            if rms > thresh:
                consecutive_loud += 1
                if consecutive_loud >= 2:
                    speech_started = True
                    speech_chunks.extend(pre_roll)
                    silence_chunks = 0
            else:
                consecutive_loud = 0
        else:
            speech_chunks.append(f32)
            if rms > thresh * 0.85:
                silence_chunks = 0
            else:
                silence_chunks += 1
            if silence_chunks >= silence_chunks_limit or len(speech_chunks) >= max_chunks:
                return "done"
        return None

    if IS_WINDOWS:
        import sounddevice as sd

        with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", blocksize=chunk_samples) as stream:
            while not stop_event.is_set():
                data, _ = stream.read(chunk_samples)
                if _process_chunk(data[:, 0]) == "done":
                    break
    else:
        proc = subprocess.Popen(
            [
                "pw-record",
                "--raw",
                "--rate", str(sample_rate),
                "--channels", "1",
                "--format", "s16",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            while not stop_event.is_set():
                raw = proc.stdout.read(chunk_bytes)
                if not raw or len(raw) < chunk_bytes:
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

    if not speech_started or len(speech_chunks) < 4:
        return np.array([], dtype=np.float32)
    return np.concatenate(speech_chunks)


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
    return None


def listen_system_audio(seconds=6):
    """Записывает системный звук (Linux: PipeWire .monitor; Windows: в разработке)."""
    if IS_WINDOWS:
        return ""
    monitor = get_system_monitor_source()
    if not monitor:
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
    except Exception:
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
        if audio.size == 0 or float(np.max(np.abs(audio))) < 0.015:
            return ""

        model = _get_whisper()
        segments, _ = model.transcribe(
            audio,
            language="ru",
            beam_size=1,
            best_of=1,
            temperature=0.0,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 350},
            condition_on_previous_text=False,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()
    except Exception:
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
