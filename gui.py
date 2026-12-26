"""
Окно-приложение Мирель (Урок 4 — Obsidian UI).

Работает поверх того же ядра (brain.py, voice.py, assistant.py),
поэтому вся логика, защита действий и память общие.
"""

import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import wave
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

from assistant import (
    extract_and_run_action,
    handle_local_command,
    load_memory,
)
from brain import (
    ask_hybrid,
    build_system_prompt,
    detect_running_game,
    load_config,
)
from voice import _get_whisper, _load_wav_float32, speak, stop_speaking

# Цвета под тему Floating Obsidian Glass
BG = "#0c0c11"
CARD = "#15151d"
CARD_LIGHT = "#20202b"
BORDER = "#2c2c3a"
TEXT = "#e4e4e7"
MUTED = "#71717a"
ACCENT = "#fafafa"
REC_RED = "#ef4444"


class MirelApp:
    def __init__(self, root):
        self.root = root
        self.memory = load_memory()
        self.config = load_config()
        self.history = []
        self.voice_enabled = True

        self.recording = False
        self.rec_proc = None
        self.rec_path = None

        name = self.memory.get("assistant_name", "Мирель")
        root.title(name)
        root.geometry("460x580")
        root.minsize(380, 440)
        root.configure(bg=BG)

        self._build_ui(name)
        self._append_msg(name, "Привет! Я готова. Пиши текстом или нажми 🎙, чтобы сказать голосом.")
        self._update_mode_badge()

    def _build_ui(self, name):
        # Верхняя шапка
        header = tk.Frame(self.root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        header.pack(fill="x", padx=12, pady=(12, 8))

        tk.Label(
            header, text=f"✦  {name}", bg=CARD, fg=ACCENT,
            font=("JetBrains Mono", 13, "bold"),
        ).pack(side="left", padx=12, pady=10)

        self.status_label = tk.Label(
            header, text="Готова", bg=CARD, fg=MUTED,
            font=("JetBrains Mono", 10),
        )
        self.status_label.pack(side="right", padx=12)

        self.mode_label = tk.Label(
            header, text="...", bg=CARD_LIGHT, fg=TEXT,
            font=("JetBrains Mono", 9), padx=8, pady=3,
        )
        self.mode_label.pack(side="right", padx=4)

        # Область чата
        chat_frame = tk.Frame(self.root, bg=BG)
        chat_frame.pack(fill="both", expand=True, padx=12, pady=4)

        self.chat = tk.Text(
            chat_frame,
            bg=CARD,
            fg=TEXT,
            insertbackground=ACCENT,
            wrap="word",
            relief="flat",
            padx=12,
            pady=12,
            font=("JetBrains Mono", 10),
            highlightbackground=BORDER,
            highlightthickness=1,
            state="disabled",
            spacing3=6,
        )
        self.chat.pack(side="left", fill="both", expand=True)

        self.chat.tag_config("user_tag", foreground="#a1a1aa", font=("JetBrains Mono", 10, "bold"))
        self.chat.tag_config("bot_tag", foreground="#ffffff", font=("JetBrains Mono", 10, "bold"))
        self.chat.tag_config("meta_tag", foreground=MUTED, font=("JetBrains Mono", 9))

        # Нижняя панель ввода
        bottom = tk.Frame(self.root, bg=BG)
        bottom.pack(fill="x", padx=12, pady=(8, 12))

        self.entry = tk.Entry(
            bottom,
            bg=CARD,
            fg=TEXT,
            insertbackground=ACCENT,
            relief="flat",
            font=("JetBrains Mono", 11),
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 8))
        self.entry.bind("<Return>", lambda _e: self.on_send())

        self.mic_btn = tk.Button(
            bottom,
            text="🎙",
            bg=CARD_LIGHT,
            fg=ACCENT,
            activebackground=BORDER,
            activeforeground=ACCENT,
            relief="flat",
            font=("JetBrains Mono", 12),
            width=3,
            command=self.on_toggle_mic,
            cursor="hand2",
        )
        self.mic_btn.pack(side="left", ipady=4, padx=(0, 6))

        self.send_btn = tk.Button(
            bottom,
            text="→",
            bg=ACCENT,
            fg="#09090b",
            activebackground="#d4d4d8",
            relief="flat",
            font=("JetBrains Mono", 12, "bold"),
            width=3,
            command=self.on_send,
            cursor="hand2",
        )
        self.send_btn.pack(side="left", ipady=4)

        # Компактная строка снизу с переключателем голоса
        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=14, pady=(0, 8))

        self.voice_btn = tk.Button(
            footer,
            text="🔊 Голос: ВКЛ",
            bg=BG,
            fg=MUTED,
            activebackground=CARD,
            activeforeground=TEXT,
            relief="flat",
            font=("JetBrains Mono", 9),
            command=self.on_toggle_voice,
            cursor="hand2",
        )
        self.voice_btn.pack(side="left")

        tk.Label(
            footer, text="Enter — отправить · 🎙 — запись/стоп",
            bg=BG, fg=MUTED, font=("JetBrains Mono", 9),
        ).pack(side="right")

    def _set_status(self, text, color=MUTED):
        self.root.after(0, lambda: self.status_label.config(text=text, fg=color))

    def _update_mode_badge(self):
        mode = self.config.get("mode", "auto")
        game = detect_running_game(self.config)
        label = "API · игра" if (mode == "api" or (mode == "auto" and game)) else "Local"
        self.mode_label.config(text=label)
        self.root.after(5000, self._update_mode_badge)

    def _append_msg(self, sender, text, tag=None, meta=None):
        def write():
            self.chat.config(state="normal")
            self.chat.insert("end", f"{sender}", tag or ("user_tag" if sender == "Ты" else "bot_tag"))
            if meta:
                self.chat.insert("end", f"  ({meta})", "meta_tag")
            self.chat.insert("end", f"\n{text}\n\n")
            self.chat.config(state="disabled")
            self.chat.see("end")

        self.root.after(0, write)

    def on_toggle_voice(self):
        self.voice_enabled = not self.voice_enabled
        if not self.voice_enabled:
            stop_speaking()
            self.voice_btn.config(text="🔇 Голос: ВЫКЛ")
        else:
            self.voice_btn.config(text="🔊 Голос: ВКЛ")

    def on_send(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        stop_speaking()
        self._append_msg("Ты", text, "user_tag")
        threading.Thread(target=self._process_message, args=(text,), daemon=True).start()

    def on_toggle_mic(self):
        if not self.recording:
            stop_speaking()
            tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            self.rec_path = Path(tmp.name)
            tmp.close()
            if IS_WINDOWS:
                import numpy as np
                import sounddevice as sd

                self._win_rec_stop = threading.Event()
                self._win_rec_chunks = []

                def _win_rec_worker():
                    try:
                        def _cb(indata, frames, time_info, status):
                            self._win_rec_chunks.append(indata.copy())
                        with sd.InputStream(samplerate=16000, channels=1, dtype="int16", callback=_cb):
                            while not self._win_rec_stop.is_set():
                                threading.Event().wait(0.05)
                    except Exception:
                        pass

                self._win_rec_thread = threading.Thread(target=_win_rec_worker, daemon=True)
                self._win_rec_thread.start()
            else:
                self.rec_proc = subprocess.Popen(
                    ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(self.rec_path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            self.recording = True
            self.mic_btn.config(bg=REC_RED, fg="#ffffff", text="■")
            self._set_status("Слушаю…", REC_RED)
        else:
            self.recording = False
            self.mic_btn.config(bg=CARD_LIGHT, fg=ACCENT, text="🎙")
            wav_path = self.rec_path
            self.rec_path = None
            if IS_WINDOWS:
                if hasattr(self, "_win_rec_stop"):
                    self._win_rec_stop.set()
                if hasattr(self, "_win_rec_thread") and self._win_rec_thread:
                    self._win_rec_thread.join(timeout=2.0)
                chunks = getattr(self, "_win_rec_chunks", [])
                if wav_path and chunks:
                    import numpy as np
                    pcm = np.concatenate(chunks, axis=0)
                    with wave.open(str(wav_path), "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(16000)
                        wf.writeframes(pcm.tobytes())
            else:
                proc = self.rec_proc
                self.rec_proc = None
                if proc:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            threading.Thread(target=self._transcribe_and_send, args=(wav_path,), daemon=True).start()

    def _transcribe_and_send(self, wav_path):
        self._set_status("Распознаю…", "#fde68a")
        try:
            if not wav_path or not wav_path.exists() or wav_path.stat().st_size < 1000:
                self._set_status("Готова")
                return
            audio = _load_wav_float32(wav_path)
            if audio.size == 0:
                self._set_status("Готова")
                return
            from voice import WHISPER_PROMPT
            model = _get_whisper()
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
            if not text:
                self._append_msg(self.memory["assistant_name"], "Ничего не расслышала, попробуй ещё раз.")
                self._set_status("Готова")
                return
            self._append_msg("Ты", text, "user_tag", meta="голос")
            self._process_message(text, input_source="voice")
        except Exception as exc:
            self._append_msg(self.memory["assistant_name"], f"Ошибка микрофона: {exc}")
            self._set_status("Готова")
        finally:
            if wav_path:
                wav_path.unlink(missing_ok=True)

    def _process_message(self, user_text, input_source="text"):
        from assistant import _log_cmd
        self._set_status("Думаю…", "#a1a1aa")
        cmd_lower = user_text.lower()
        name = self.memory["assistant_name"]
        _log_cmd("gui_entry", user_text, f"input={input_source} voice={self.voice_enabled}")

        local_reply, should_exit = handle_local_command(user_text, self.memory, self.config, input_source=input_source)
        if local_reply is not None:
            self._append_msg(self.memory["assistant_name"], local_reply, "bot_tag")
            if self.voice_enabled:
                short = "Вот список команд." if cmd_lower in ("помощь", "help") else local_reply
                speak(short, blocking=should_exit)
            self._set_status("Готова")
            if should_exit:
                self.root.after(0, self.root.destroy)
            return

        messages = [{"role": "system", "content": build_system_prompt(self.memory)}]
        messages.extend(self.history[-10:])
        messages.append({"role": "user", "content": user_text})

        raw_reply, source = ask_hybrid(messages, self.config)
        reply = extract_and_run_action(raw_reply, self.memory, user_text=user_text)

        if source != "none":
            self.history.append({"role": "user", "content": user_text})
            self.history.append({"role": "assistant", "content": reply})

        meta = source if source != "none" else None
        self._append_msg(name, reply, "bot_tag", meta=meta)
        if self.voice_enabled:
            self._set_status("Говорю…", "#e4e4e7")
            speak(reply)
        self._set_status("Готова")


def main():
    root = tk.Tk()
    MirelApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
