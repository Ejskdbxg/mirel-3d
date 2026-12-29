#!/usr/bin/env python3
"""
Автономное рисование Мирель от скуки (idle doodling) + галерея data/mirel_gallery/.

Особенности:
  - Сохраняет работы строго внутри data/mirel_gallery/ (без записи на рабочий стол и без path traversal).
  - Поддерживает ротацию последних N работ в gallery.json.
  - Базовый локальный рендер (Pillow или чистый SVG, если Pillow не установлен) + чистый хук external_generator.
"""

import json
import math
import os
import random
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(sys.executable).parent if IS_FROZEN else Path(__file__).resolve().parent
GALLERY_DIR = BASE_DIR / "data" / "mirel_gallery"
GALLERY_INDEX = GALLERY_DIR / "gallery.json"
LOG_FILE = BASE_DIR / "mirel.log"

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._\-]{1,120}$")


def _log_draw(msg):
    line = f"[draw] {msg}"
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as lf:
            lf.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
    except OSError:
        pass


def get_gallery_dir():
    GALLERY_DIR.mkdir(parents=True, exist_ok=True)
    return GALLERY_DIR


def resolve_gallery_file(filename):
    """Безопасно резолвит файл строго внутри data/mirel_gallery/ (защита от path traversal)."""
    raw = str(filename or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or not _SAFE_FILENAME_RE.match(raw):
        return None
    gdir = get_gallery_dir().resolve()
    cand = (gdir / raw).resolve()
    if cand.parent != gdir or not cand.is_file():
        return None
    return cand


def load_gallery_index():
    get_gallery_dir()
    if not GALLERY_INDEX.exists():
        return []
    try:
        data = json.loads(GALLERY_INDEX.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return []


def _save_gallery_index(items):
    get_gallery_dir()
    tmp = GALLERY_DIR / f".gallery_{os.getpid()}.tmp"
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, GALLERY_INDEX)


def _pick_theme_and_palette(mood="idle", topic=""):
    m = str(mood or "idle").strip().lower()
    palettes = {
        "happy": ("#1b1429", "#ff7eb6", "#ffd166", "#7bdff2", "Солнечный набросок"),
        "love": ("#241123", "#ff5d8f", "#ffacc5", "#ffe5ec", "Сердечки для тебя"),
        "blushing": ("#261420", "#ff758f", "#ffb3c1", "#fff0f3", "Смущённый эскиз"),
        "sad": ("#10192b", "#64dfdf", "#5e60ce", "#caf0f8", "Дождливое небо"),
        "surprised": ("#17142b", "#f72585", "#4cc9f0", "#ffd166", "Искры вдохновения"),
        "smug": ("#161b22", "#c77dff", "#72efdd", "#ffbe0b", "Хитрый портрет котика"),
        "idle": ("#131626", "#9d4edd", "#f472b6", "#93c5fd", "Ночной космо-дудл"),
    }
    bg, c1, c2, c3, default_title = palettes.get(m, palettes["idle"])
    clean_topic = re.sub(r"[^\wа-яА-ЯёЁ ,.\-!?]+", "", str(topic or "")).strip()[:42]
    title = clean_topic if clean_topic else default_title
    return bg, c1, c2, c3, title


def _render_pillow_doodle(out_path, mood="idle", topic="", seed=None):
    from PIL import Image, ImageDraw, ImageFont

    rng = random.Random(seed if seed is not None else time.time_ns())
    bg, c1, c2, c3, title = _pick_theme_and_palette(mood, topic)
    w, h = 512, 512
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)

    # Мягкий градиент/сетка фона
    for y in range(0, h, 8):
        alpha = y / h
        r = int(int(bg[1:3], 16) * (1 - 0.35 * alpha) + int(c1[1:3], 16) * (0.22 * alpha))
        g = int(int(bg[3:5], 16) * (1 - 0.35 * alpha) + int(c1[3:5], 16) * (0.22 * alpha))
        b = int(int(bg[5:7], 16) * (1 - 0.35 * alpha) + int(c1[5:7], 16) * (0.22 * alpha))
        draw.rectangle([0, y, w, y + 8], fill=(min(255, r), min(255, g), min(255, b)))

    # Звёздочки и круги
    for _ in range(28):
        sx = rng.randint(24, w - 24)
        sy = rng.randint(24, h - 90)
        sr = rng.randint(2, 6)
        col = rng.choice([c1, c2, c3, "#ffffff"])
        draw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=col)

    # Стилизованный милый маскот/котик/цветок в центре
    cx, cy = w // 2, h // 2 - 20
    style = rng.choice(["cat", "stars", "heart"])
    if style == "cat":
        # Ушки
        draw.polygon([(cx - 78, cy - 35), (cx - 56, cy - 110), (cx - 16, cy - 68)], fill=c2, outline=c3)
        draw.polygon([(cx + 78, cy - 35), (cx + 56, cy - 110), (cx + 16, cy - 68)], fill=c2, outline=c3)
        # Голова
        draw.ellipse([cx - 86, cy - 75, cx + 86, cy + 75], fill=c1, outline=c3, width=4)
        # Глаза
        draw.ellipse([cx - 42, cy - 22, cx - 20, cy + 4], fill="#ffffff")
        draw.ellipse([cx + 20, cy - 22, cx + 42, cy + 4], fill="#ffffff")
        draw.ellipse([cx - 35, cy - 15, cx - 25, cy - 1], fill=bg)
        draw.ellipse([cx + 25, cy - 15, cx + 35, cy - 1], fill=bg)
        # Румянец и улыбка
        draw.ellipse([cx - 58, cy + 8, cx - 36, cy + 22], fill=c2)
        draw.ellipse([cx + 36, cy + 8, cx + 58, cy + 22], fill=c2)
        draw.arc([cx - 18, cy + 4, cx + 18, cy + 26], start=15, end=165, fill="#ffffff", width=3)
    elif style == "heart":
        pts = []
        for deg in range(0, 360, 4):
            t = math.radians(deg)
            hx = 16 * (math.sin(t) ** 3)
            hy = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
            pts.append((cx + hx * 5.6, cy + hy * 5.6))
        draw.polygon(pts, fill=c1, outline=c3)
        for k in range(3):
            rr = 95 + k * 24
            draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=c2, width=2)
    else:
        # Космический кристалл / спираль
        for k in range(12):
            ang = k * (math.pi / 6.0) + rng.uniform(-0.1, 0.1)
            r_out = rng.randint(85, 145)
            x2 = cx + math.cos(ang) * r_out
            y2 = cy + math.sin(ang) * r_out
            draw.line([(cx, cy), (x2, y2)], fill=rng.choice([c1, c2, c3]), width=5)
            draw.ellipse([x2 - 12, y2 - 12, x2 + 12, y2 + 12], fill=c3)
        draw.ellipse([cx - 38, cy - 38, cx + 38, cy + 38], fill=c2, outline="#ffffff", width=3)

    # Подпись внизу
    draw.rectangle([24, h - 68, w - 24, h - 22], fill="#0d0f1a", outline=c2, width=2)
    try:
        font = ImageFont.load_default()
    except Exception:
        font = None
    label = f"Mirel Doodle: {title}"
    draw.text((38, h - 52), label, fill="#f8fafc", font=font)
    img.save(str(out_path), format="PNG")
    return title


def _render_svg_doodle(out_path, mood="idle", topic="", seed=None):
    rng = random.Random(seed if seed is not None else time.time_ns())
    bg, c1, c2, c3, title = _pick_theme_and_palette(mood, topic)
    stars = "\n".join(
        f'<circle cx="{rng.randint(25, 487)}" cy="{rng.randint(25, 415)}" r="{rng.randint(2, 6)}" fill="{rng.choice([c1, c2, c3, "#ffffff"])}" opacity="0.85"/>'
        for _ in range(26)
    )
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <rect width="512" height="512" fill="{bg}"/>
  {stars}
  <circle cx="256" cy="230" r="88" fill="{c1}" stroke="{c3}" stroke-width="5"/>
  <circle cx="224" cy="216" r="11" fill="#ffffff"/>
  <circle cx="288" cy="216" r="11" fill="#ffffff"/>
  <ellipse cx="204" cy="242" rx="14" ry="8" fill="{c2}"/>
  <ellipse cx="308" cy="242" rx="14" ry="8" fill="{c2}"/>
  <path d="M 238 248 Q 256 266 274 248" fill="none" stroke="#ffffff" stroke-width="4" stroke-linecap="round"/>
  <rect x="24" y="440" width="464" height="48" rx="10" fill="#0d0f1a" stroke="{c2}" stroke-width="2"/>
  <text x="42" y="470" fill="#f8fafc" font-family="sans-serif" font-size="16">Mirel Doodle: {title}</text>
</svg>
"""
    Path(out_path).write_text(svg, encoding="utf-8")
    return title


def generate_doodle(mood="idle", topic="", max_items=12, external_generator=None):
    """
    Рисует новую картинку в data/mirel_gallery/ и обновляет gallery.json с ротацией.
    Возвращает dict с filename, url, title, mood, engine, created_at, path.
    """
    gdir = get_gallery_dir()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    uid = uuid.uuid4().hex[:6]

    filename = f"doodle_{stamp}_{uid}.png"
    out_path = gdir / filename
    engine = "pillow"
    title = ""

    # Чистый хук под внешний/локальный image-gen (если передан)
    if callable(external_generator):
        try:
            ext_res = external_generator(out_path=out_path, mood=mood, topic=topic)
            if isinstance(ext_res, dict) and ext_res.get("ok") and Path(ext_res.get("path", out_path)).exists():
                used_p = Path(ext_res.get("path", out_path))
                filename = used_p.name
                out_path = used_p
                title = str(ext_res.get("title") or topic or "Рисунок Мирель")
                engine = str(ext_res.get("engine") or "external")
        except Exception as exc:
            _log_draw(f"external_generator error (falling back to local): {exc}")

    if not title:
        try:
            title = _render_pillow_doodle(out_path, mood=mood, topic=topic)
            engine = "pillow"
        except Exception as exc:
            _log_draw(f"pillow unavailable/error ({exc}), using SVG renderer")
            filename = f"doodle_{stamp}_{uid}.svg"
            out_path = gdir / filename
            title = _render_svg_doodle(out_path, mood=mood, topic=topic)
            engine = "svg"

    item = {
        "filename": filename,
        "url": f"/gallery/{filename}",
        "title": title,
        "mood": str(mood or "idle"),
        "topic": str(topic or ""),
        "engine": engine,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }

    items = load_gallery_index()
    items.append(item)
    limit = max(1, int(max_items or 12))
    while len(items) > limit:
        old = items.pop(0)
        old_p = resolve_gallery_file(old.get("filename", ""))
        if old_p:
            try:
                old_p.unlink()
            except OSError:
                pass
    _save_gallery_index(items)
    _log_draw(f"created file={filename} engine={engine} mood={item['mood']} title={title!r} gallery_count={len(items)}")
    return dict(item, path=str(out_path))


if __name__ == "__main__":
    res = generate_doodle(mood="happy", topic="Тестовый рисунок")
    print(json.dumps(res, ensure_ascii=False, indent=2))
