"""
Нативный GTK4-лаунчер Мирель для Wayland / Niri.

Плюсы перед tkinter:
  • нативный Wayland → русская/украинская/английская раскладка работают идеально;
  • красивый Obsidian-стиль на CSS (как у твоего Waybar);
  • не виснет: ИИ, голос и микрофон работают в отдельном процессе worker.py.
"""

import json
import subprocess
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

IS_WINDOWS = sys.platform == "win32"
APP_DIR = Path(__file__).parent
ASSETS_DIR = APP_DIR / "assets"
VENV_PYTHON = APP_DIR / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
WORKER_SCRIPT = APP_DIR / "worker.py"

CSS = b"""
window {
    background-color: #0c0c11;
    color: #e4e4e7;
    font-family: "Iosevka Nerd Font", "JetBrains Mono", sans-serif;
}

.header-bar {
    background-color: #15151d;
    border: 1px solid #2c2c3a;
    border-radius: 12px;
    padding: 8px 14px;
}

.title-label {
    color: #fafafa;
    font-size: 15px;
    font-weight: 700;
}

.mode-badge {
    background-color: #20202b;
    color: #e4e4e7;
    border-radius: 8px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
}

.status-label {
    color: #71717a;
    font-size: 11px;
    font-weight: 600;
}

.status-listening {
    color: #f87171;
}

.status-thinking {
    color: #fde68a;
}

.status-speaking {
    color: #f4f4f5;
}

.avatar-card {
    background-color: #15151d;
    border: 1px solid #2c2c3a;
    border-radius: 14px;
    padding: 6px;
}

.avatar-card.listening {
    border-color: #ef4444;
}

.avatar-card.thinking {
    border-color: #eab308;
}

.avatar-card.speaking {
    border-color: #a1a1aa;
}

.avatar-card.blushing {
    border-color: #f472b6;
}

.avatar-card.angry {
    border-color: #dc2626;
}

.avatar-card.music {
    border-color: #38bdf8;
}

.avatar-pic {
    border-radius: 10px;
}

.chat-box {
    background-color: #15151d;
    border: 1px solid #2c2c3a;
    border-radius: 12px;
}

.msg-card-user {
    background-color: #1d1d28;
    border: 1px solid #2c2c3a;
    border-radius: 10px;
    padding: 8px 12px;
}

.msg-card-bot {
    background-color: #121218;
    border: 1px solid #252532;
    border-radius: 10px;
    padding: 8px 12px;
}

.msg-sender-user {
    color: #a1a1aa;
    font-size: 11px;
    font-weight: 700;
}

.msg-sender-bot {
    color: #fafafa;
    font-size: 11px;
    font-weight: 700;
}

.msg-meta {
    color: #71717a;
    font-size: 10px;
}

.msg-text {
    color: #e4e4e7;
    font-size: 13px;
}

entry.mirel-entry {
    background-color: #15151d;
    color: #fafafa;
    border: 1px solid #2c2c3a;
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 13px;
    min-height: 22px;
}

entry.mirel-entry:focus {
    border-color: #52525b;
}

button.icon-btn {
    background-color: #20202b;
    color: #fafafa;
    border: 1px solid #2c2c3a;
    border-radius: 10px;
    min-width: 42px;
    font-size: 14px;
    font-weight: 700;
}

button.icon-btn:hover {
    background-color: #2c2c3a;
}

button.mic-recording {
    background-color: #ef4444;
    border-color: #f87171;
    color: #ffffff;
}

button.send-btn {
    background-color: #fafafa;
    color: #09090b;
    border-radius: 10px;
    min-width: 42px;
    font-size: 15px;
    font-weight: 700;
}

button.send-btn:hover {
    background-color: #d4d4d8;
}

button.footer-btn {
    background: transparent;
    color: #a1a1aa;
    border: none;
    font-size: 11px;
    padding: 2px 4px;
}

button.footer-btn:hover {
    color: #fafafa;
}

.footer-hint {
    color: #71717a;
    font-size: 11px;
}
"""


class MirelWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Мирель")
        self.set_default_size(480, 740)
        self.recording = False
        self.voice_enabled = True
        self.worker = None
        self.current_kind = "idle"
        self.current_mood = "idle"
        self.music_playing = False
        self._mood_timer = None
        self._talk_open = False
        self._talk_timer = None
        self.sprites = {
            name: str(ASSETS_DIR / f"{name}.jpg")
            for name in ("idle", "listening", "thinking", "speaking", "blushing", "angry", "music")
            if (ASSETS_DIR / f"{name}.jpg").exists()
        }

        self._load_css()
        self._build_ui()
        self._start_worker()
        self.connect("close-request", self._on_close)

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(12)
        root.set_margin_bottom(10)
        root.set_margin_start(12)
        root.set_margin_end(12)
        self.set_child(root)

        # Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("header-bar")
        root.append(header)

        self.title_label = Gtk.Label(label="✦  Мирель")
        self.title_label.add_css_class("title-label")
        self.title_label.set_halign(Gtk.Align.START)
        self.title_label.set_hexpand(True)
        header.append(self.title_label)

        self.mode_label = Gtk.Label(label="Local")
        self.mode_label.add_css_class("mode-badge")
        header.append(self.mode_label)

        self.status_label = Gtk.Label(label="Готова")
        self.status_label.add_css_class("status-label")
        header.append(self.status_label)

        # 2D Avatar card
        if self.sprites:
            self.avatar_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            self.avatar_card.add_css_class("avatar-card")
            self.avatar_card.set_halign(Gtk.Align.CENTER)
            root.append(self.avatar_card)

            self.avatar_pic = Gtk.Picture.new_for_filename(self.sprites.get("idle", next(iter(self.sprites.values()))))
            self.avatar_pic.add_css_class("avatar-pic")
            self.avatar_pic.set_size_request(196, 196)
            self.avatar_pic.set_content_fit(Gtk.ContentFit.COVER)
            self.avatar_card.append(self.avatar_pic)
        else:
            self.avatar_card = None
            self.avatar_pic = None

        # Chat scroll area
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_vexpand(True)
        self.scroll.add_css_class("chat-box")
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root.append(self.scroll)

        self.chat_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.chat_list.set_margin_top(10)
        self.chat_list.set_margin_bottom(10)
        self.chat_list.set_margin_start(10)
        self.chat_list.set_margin_end(10)
        self.scroll.set_child(self.chat_list)

        # Input row
        input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        root.append(input_row)

        self.entry = Gtk.Entry()
        self.entry.add_css_class("mirel-entry")
        self.entry.set_placeholder_text("Напиши Мирель…")
        self.entry.set_hexpand(True)
        self.entry.connect("activate", lambda _e: self._on_send())
        input_row.append(self.entry)

        self.eye_btn = Gtk.Button(label="👁")
        self.eye_btn.add_css_class("icon-btn")
        self.eye_btn.set_tooltip_text("Посмотреть экран (демку)")
        self.eye_btn.connect("clicked", lambda _b: self._on_look_screen())
        input_row.append(self.eye_btn)

        self.btn_3d = Gtk.Button(label="3D")
        self.btn_3d.add_css_class("icon-btn")
        self.btn_3d.set_tooltip_text("Открыть 3D-модель Мирель")
        self.btn_3d.connect("clicked", lambda _b: self._on_open_3d())
        input_row.append(self.btn_3d)

        self.mic_btn = Gtk.Button(label="🎙")
        self.mic_btn.add_css_class("icon-btn")
        self.mic_btn.connect("clicked", lambda _b: self._on_toggle_mic())
        input_row.append(self.mic_btn)

        send_btn = Gtk.Button(label="→")
        send_btn.add_css_class("send-btn")
        send_btn.connect("clicked", lambda _b: self._on_send())
        input_row.append(send_btn)

        # Footer
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.append(footer)

        self.voice_btn = Gtk.Button(label="🔊 Голос: ВКЛ")
        self.voice_btn.add_css_class("footer-btn")
        self.voice_btn.connect("clicked", lambda _b: self._on_toggle_voice())
        footer.append(self.voice_btn)

        hint = Gtk.Label(label="Enter — отправить · 🎙 — запись/стоп")
        hint.add_css_class("footer-hint")
        hint.set_hexpand(True)
        hint.set_halign(Gtk.Align.END)
        footer.append(hint)

        self.entry.grab_focus()

    def _start_worker(self):
        self.worker = subprocess.Popen(
            [str(VENV_PYTHON), str(WORKER_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(APP_DIR),
        )
        threading.Thread(target=self._read_worker_events, daemon=True).start()

    def _send_worker(self, payload):
        if self.worker and self.worker.stdin and self.worker.poll() is None:
            try:
                self.worker.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self.worker.stdin.flush()
            except OSError:
                pass

    def _read_worker_events(self):
        for line in self.worker.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            GLib.idle_add(self._handle_event, event)

    def _handle_event(self, event):
        etype = event.get("event")
        if etype == "ready":
            name = event.get("name", "Мирель")
            self.set_title(name)
            self.title_label.set_text(f"✦  {name}")
        elif etype == "mode":
            self.mode_label.set_text(event.get("label", "Local"))
        elif etype == "status":
            self.status_label.set_text(event.get("text", "Готова"))
            for cls in ("status-listening", "status-thinking", "status-speaking"):
                self.status_label.remove_css_class(cls)
            kind = event.get("kind") or "idle"
            if kind in ("listening", "thinking", "speaking"):
                self.status_label.add_css_class(f"status-{kind}")
            self._set_avatar_state(kind)
        elif etype == "mood":
            self._set_mood(event.get("mood", "idle"))
        elif etype == "music":
            self._set_music_playing(bool(event.get("playing", False)))
        elif etype == "msg":
            self._append_msg(event.get("sender", ""), event.get("text", ""), event.get("meta"))
        elif etype == "quit":
            self.close()
        return False

    def _append_msg(self, sender, text, meta=None):
        is_user = sender == "Ты"
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        card.add_css_class("msg-card-user" if is_user else "msg-card-bot")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sender_lbl = Gtk.Label(label=sender)
        sender_lbl.add_css_class("msg-sender-user" if is_user else "msg-sender-bot")
        sender_lbl.set_halign(Gtk.Align.START)
        top.append(sender_lbl)

        if meta:
            meta_lbl = Gtk.Label(label=f"({meta})")
            meta_lbl.add_css_class("msg-meta")
            top.append(meta_lbl)

        card.append(top)

        body = Gtk.Label(label=text)
        body.add_css_class("msg-text")
        body.set_wrap(True)
        body.set_xalign(0.0)
        body.set_selectable(True)
        card.append(body)

        self.chat_list.append(card)
        GLib.idle_add(self._scroll_bottom)

    def _set_mood(self, mood):
        if mood not in self.sprites:
            mood = "idle"
        self.current_mood = mood
        if self._mood_timer is not None:
            GLib.source_remove(self._mood_timer)
            self._mood_timer = None
        if mood != "idle":
            self._show_sprite(mood)
            for cls in ("blushing", "angry"):
                self.avatar_card.remove_css_class(cls)
            self.avatar_card.add_css_class(mood)
            self._mood_timer = GLib.timeout_add_seconds(5, self._reset_mood)

    def _idle_sprite_name(self):
        if self.current_mood != "idle" and self.current_mood in self.sprites:
            return self.current_mood
        if self.music_playing and "music" in self.sprites:
            return "music"
        return "idle"

    def _set_music_playing(self, playing):
        self.music_playing = playing
        if self.avatar_card:
            if playing:
                self.avatar_card.add_css_class("music")
            else:
                self.avatar_card.remove_css_class("music")
        if self.current_kind == "idle":
            self._show_sprite(self._idle_sprite_name())

    def _reset_mood(self):
        self.current_mood = "idle"
        self._mood_timer = None
        if self.avatar_card:
            for cls in ("blushing", "angry"):
                self.avatar_card.remove_css_class(cls)
        if self.current_kind == "idle":
            self._show_sprite(self._idle_sprite_name())
        return False

    def _set_avatar_state(self, kind):
        if not self.avatar_pic or not self.avatar_card:
            return
        self.current_kind = kind
        for cls in ("listening", "thinking", "speaking"):
            self.avatar_card.remove_css_class(cls)
        if kind in ("listening", "thinking", "speaking"):
            self.avatar_card.add_css_class(kind)

        if self._talk_timer is not None:
            GLib.source_remove(self._talk_timer)
            self._talk_timer = None

        if kind == "speaking":
            self._talk_open = True
            self._show_sprite("speaking")
            self._talk_timer = GLib.timeout_add(230, self._tick_talk_animation)
        elif kind == "idle":
            self._show_sprite(self._idle_sprite_name())
        else:
            self._show_sprite(kind if kind in self.sprites else "idle")

    def _tick_talk_animation(self):
        if self.current_kind != "speaking":
            self._talk_timer = None
            return False
        self._talk_open = not self._talk_open
        closed_sprite = self._idle_sprite_name()
        self._show_sprite("speaking" if self._talk_open else closed_sprite)
        return True

    def _show_sprite(self, name):
        path = self.sprites.get(name) or self.sprites.get("idle")
        if path and self.avatar_pic:
            self.avatar_pic.set_filename(path)

    def _scroll_bottom(self):
        adj = self.scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    def _on_send(self):
        text = self.entry.get_text().strip()
        if not text:
            return
        self.entry.set_text("")
        self._append_msg("Ты", text)
        self._send_worker({"cmd": "text", "text": text})

    def _on_open_3d(self):
        script = APP_DIR / "mirel_3d.py"
        if script.exists():
            py_exe = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable
            kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if not IS_WINDOWS:
                kwargs["start_new_session"] = True
            subprocess.Popen([py_exe, str(script)], **kwargs)

    def _on_look_screen(self):
        self._append_msg("Ты", "Посмотри экран и послушай звук (6 сек)", "экран + звук")
        self._send_worker({"cmd": "screen", "with_audio": True})

    def _on_toggle_mic(self):
        if not self.recording:
            self.recording = True
            self.mic_btn.set_label("■")
            self.mic_btn.add_css_class("mic-recording")
            self._send_worker({"cmd": "mic_start"})
        else:
            self.recording = False
            self.mic_btn.set_label("🎙")
            self.mic_btn.remove_css_class("mic-recording")
            self._send_worker({"cmd": "mic_stop"})

    def _on_toggle_voice(self):
        self.voice_enabled = not self.voice_enabled
        self.voice_btn.set_label("🔊 Голос: ВКЛ" if self.voice_enabled else "🔇 Голос: ВЫКЛ")
        self._send_worker({"cmd": "voice_toggle", "enabled": self.voice_enabled})

    def _on_close(self, _win):
        if self.worker and self.worker.poll() is None:
            self.worker.terminate()
        return False


class MirelApplication(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="local.mirel.assistant")

    def do_activate(self):
        win = MirelWindow(self)
        win.present()


def main():
    app = MirelApplication()
    sys.exit(app.run(None))


if __name__ == "__main__":
    main()
