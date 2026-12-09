"""Screen translator: freeze the screen, drag a box around any text, and see the
translation drawn over a blurred copy of that box (like Google Lens / Circle to Search).
"""
import base64
import io
import json
import math
import queue
import threading
import tkinter as tk
import urllib.error
import urllib.request

import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageGrab, ImageTk

FONT_REGULAR = r"C:\Windows\Fonts\segoeui.ttf"
FONT_BOLD = r"C:\Windows\Fonts\segoeuib.ttf"
RTL_LANGUAGES = {"arabic", "hebrew", "persian", "farsi", "urdu"}
MAX_UPLOAD_BYTES = 2_800_000  # base64 grows it by 4/3; Vercel caps bodies at 4.5 MB


# ------------------------------------------------------------------ text drawing
def _font(size, bold=False):
    try:
        return ImageFont.truetype(FONT_BOLD if bold else FONT_REGULAR, size)
    except OSError:
        return ImageFont.load_default()


def _visual(text, rtl):
    """Pillow here has no complex-text layout: shape Arabic and reorder it ourselves."""
    return get_display(arabic_reshaper.reshape(text)) if rtl else text


def _wrap(text, font, max_width, rtl):
    lines = []
    for paragraph in text.splitlines() or [""]:
        words, line = paragraph.split(), ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if not line or font.getlength(_visual(candidate, rtl)) <= max_width:
                line = candidate
            else:
                lines.append(line)
                line = word
        lines.append(line)
    return lines


def _fit(text, width, height, rtl, max_size, min_size=10):
    """Largest font size whose wrapped text fits in width x height."""
    size = max(min_size, int(max_size))
    while True:
        font = _font(size)
        lines = _wrap(text, font, width, rtl)
        line_h = int(size * 1.35)
        if (len(lines) * line_h <= height
                and all(font.getlength(_visual(l, rtl)) <= width for l in lines)) or size <= min_size:
            return font, lines, line_h
        size -= 1


def _draw_text(draw, text, box, rtl, max_size, color=(20, 20, 30), valign="top"):
    x0, y0, x1, y1 = box
    width, height = max(1, x1 - x0), max(1, y1 - y0)
    font, lines, line_h = _fit(text, width, height, rtl, max_size)
    y = y0 if valign == "top" else y0 + max(0, (height - len(lines) * line_h) // 2)
    for line in lines:
        visual = _visual(line, rtl)
        w = font.getlength(visual)
        x = x1 - w if rtl else x0
        draw.text((x, y), visual, font=font, fill=color)
        y += line_h


# ------------------------------------------------------------------ colours
def _pixels(img, box, step=2):
    x0, y0, x1, y1 = (max(0, int(v)) for v in box)
    x1, y1 = min(img.width, x1), min(img.height, y1)
    px = img.load()
    return [px[x, y] for y in range(y0, y1, step) for x in range(x0, x1, step)]


def _median(colors):
    if not colors:
        return (255, 255, 255)
    return tuple(sorted(c[i] for c in colors)[len(colors) // 2] for i in range(3))


def _dist(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def _background(img, box):
    """Most common colour in a thin ring just outside the box: what the text sits on."""
    x0, y0, x1, y1 = box
    ring = []
    for edge in ((x0 - 3, y0 - 3, x1 + 3, y0), (x0 - 3, y1, x1 + 3, y1 + 3),
                 (x0 - 3, y0, x0, y1), (x1, y0, x1 + 3, y1)):
        ring += _pixels(img, edge, step=1)
    ring = ring or _pixels(img, box)
    buckets = {}
    for c in ring:
        buckets.setdefault((c[0] // 8, c[1] // 8, c[2] // 8), []).append(c)
    return _median(max(buckets.values(), key=len))


def _foreground(img, box, bg):
    """Text colour: the pixels inside the box that differ most from the background."""
    inside = _pixels(img, box)
    far = sorted(inside, key=lambda c: _dist(c, bg), reverse=True)[: max(1, len(inside) // 12)]
    fg = _median(far)
    if _dist(fg, bg) < 120:  # too close to read: fall back to black or white
        fg = (20, 20, 20) if sum(bg) > 382 else (240, 240, 240)
    return fg


INK = 140  # colour distance from the background that counts as text


def _ink_runs(src, bg, x0, x1, y0, y1):
    """Vertical runs of rows [start, end) that contain text pixels between x0 and x1."""
    px = src.load()
    rows = []
    for y in range(y0, y1):
        rows.append(any(_dist(px[x, y], bg) > INK for x in range(x0, x1, 2)))
    runs, start = [], None
    for i, ink in enumerate(rows + [False]):
        if ink and start is None:
            start = i
        elif not ink and start is not None:
            runs.append([y0 + start, y0 + i])
            start = None
    # Join runs split by a 1-2 px gap (dots, accents): they're the same text line.
    merged = []
    for r in runs:
        if merged and r[0] - merged[-1][1] <= 2:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    return merged


def _locate(src, seed, window):
    """Gemini's boxes are only roughly placed. Starting from one, find where the text
    really is: the rows and columns near it whose pixels stand out from the background.
    Returns (box, line_count, glyph_height) or None."""
    w, h = src.size
    sx0, sy0, sx1, sy1 = seed
    wx0, wy0, wx1, wy1 = window
    bg = _background(src, seed)
    runs = _ink_runs(src, bg, max(wx0, sx0), min(wx1, sx1), wy0, wy1)
    if not runs:
        return None
    centre = (sy0 + sy1) / 2
    overlapping = [i for i, r in enumerate(runs) if r[1] > sy0 and r[0] < sy1]
    if overlapping:
        lo, hi = overlapping[0], overlapping[-1]
    else:
        lo = hi = min(range(len(runs)), key=lambda i: abs((runs[i][0] + runs[i][1]) / 2 - centre))
    glyph = sorted(r[1] - r[0] for r in runs[lo:hi + 1])[(hi - lo) // 2]
    gap_max = max(3, glyph * 0.9)  # line spacing inside a paragraph; bigger gaps = next block
    while lo > 0 and runs[lo][0] - runs[lo - 1][1] <= gap_max:
        lo -= 1
    while hi < len(runs) - 1 and runs[hi + 1][0] - runs[hi][1] <= gap_max:
        hi += 1
    y0, y1 = runs[lo][0], runs[hi][1]
    px = src.load()
    cols = [x for x in range(wx0, wx1) if any(_dist(px[x, y], bg) > INK for y in range(y0, y1, 2))]
    if not cols:
        return None
    return [cols[0], y0, cols[-1] + 1, y1], hi - lo + 1, glyph


def render_translation(crop, result, rtl, mode="lines"):
    """The selection as it looks on screen, with each text block painted over in its own
    background colour and the translation written in the original text colour and size."""
    w, h = crop.size
    src = crop.convert("RGB")
    blocks = result.get("blocks") or []
    full = result.get("full_translation") or "\n".join(b["translation"] for b in blocks)

    if mode == "lines" and blocks:
        out = src.copy()
        draw = ImageDraw.Draw(out)
        seeds = []
        for b in blocks:
            ymin, xmin, ymax, xmax = b["box_2d"]
            seeds.append([int(xmin * w / 1000), int(ymin * h / 1000), int(xmax * w / 1000), int(ymax * h / 1000)])
        order = sorted(range(len(blocks)), key=lambda i: seeds[i][1])
        for rank, i in enumerate(order):
            seed, b = seeds[i], blocks[i]
            # Search between the neighbouring blocks, and a little wider than the seed.
            top = seeds[order[rank - 1]][3] if rank > 0 else 0
            bottom = seeds[order[rank + 1]][1] if rank + 1 < len(order) else h
            margin = int(w * 0.08)
            window = [max(0, seed[0] - margin), max(0, min(top, seed[1])),
                      min(w, seed[2] + margin), min(h, max(bottom, seed[3]))]
            found = _locate(src, seed, window)
            if found:
                box, lines, glyph = found
            else:
                box, lines = seed, max(1, int(b.get("line_count") or 1))
                glyph = (seed[3] - seed[1]) / lines * 0.75
            bg = _background(src, box)
            fg = _foreground(src, box, bg)
            pad = max(2, int(glyph * 0.35))
            cover = [max(0, box[0] - pad), max(0, box[1] - pad), min(w, box[2] + pad), min(h, box[3] + pad)]
            # The translation may need more lines than the original: let it use the free space below.
            room = [cover[0], cover[1], cover[2], max(cover[3], min(h, window[3]) - pad)]
            size = max(10, int(glyph * 1.05))
            font, text_lines, line_h = _fit(b["translation"], room[2] - room[0] - 4, room[3] - room[1], rtl, size)
            used = cover[1] + len(text_lines) * line_h
            draw.rectangle([cover[0], cover[1], cover[2], max(cover[3], min(h, used))], fill=bg)
            y = cover[1] + max(0, (cover[3] - cover[1] - len(text_lines) * line_h) // 2)
            for line in text_lines:
                visual = _visual(line, rtl)
                lw = font.getlength(visual)
                x = cover[2] - 2 - lw if rtl else cover[0] + 2
                draw.text((x, y), visual, font=font, fill=fg)
                y += line_h
        return out

    bg = _background(src, [3, 3, w - 3, h - 3])
    fg = _foreground(src, [0, 0, w, h], bg)
    out = src.filter(ImageFilter.GaussianBlur(max(4, min(w, h) / 40)))
    out = Image.blend(out, Image.new("RGB", out.size, bg), 0.85)
    draw = ImageDraw.Draw(out)
    pad = max(8, min(w, h) // 20)
    text = full or "No text found"
    _draw_text(draw, text, [pad, pad, w - pad, h - pad], rtl and bool(full),
               max_size=min(28, h / 3), color=fg, valign="middle")
    return out


# ------------------------------------------------------------------ rounded selection
CORNER = 4  # px radius of the selection's corners: just softened


def _radius(box):
    x0, y0, x1, y1 = box
    return max(0, min(CORNER, (x1 - x0) / 2, (y1 - y0) / 2))


def rounded_path(box, step=6):
    """Points around a rounded rectangle, clockwise from the top-left corner's end."""
    x0, y0, x1, y1 = box
    r = _radius(box)
    pts = []

    def edge(ax, ay, bx, by):
        n = max(1, int(math.hypot(bx - ax, by - ay) / step))
        pts.extend((ax + (bx - ax) * k / n, ay + (by - ay) * k / n) for k in range(n))

    def arc(cx, cy, a0):
        n = max(3, int(r * math.pi / 2 / 3))  # ~3 px per segment keeps corners smooth
        pts.extend((cx + r * math.cos(math.radians(a0 + 90 * k / n)),
                    cy + r * math.sin(math.radians(a0 + 90 * k / n))) for k in range(n))

    edge(x0 + r, y0, x1 - r, y0)
    arc(x1 - r, y0 + r, -90)
    edge(x1, y0 + r, x1, y1 - r)
    arc(x1 - r, y1 - r, 0)
    edge(x1 - r, y1, x0 + r, y1)
    arc(x0 + r, y1 - r, 90)
    edge(x0, y1 - r, x0, y0 + r)
    arc(x0 + r, y0 + r, 180)
    pts.append(pts[0])
    return pts


def rounded_onto(top, bottom, box):
    """`top` with rounded corners, the corners showing `bottom` (the dimmed screen)."""
    mask = Image.new("L", top.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, top.width - 1, top.height - 1], radius=_radius(box), fill=255)
    return Image.composite(top.convert("RGB"), bottom.convert("RGB"), mask)


# ------------------------------------------------------------------ API
def encode_image(img):
    img = img.convert("RGB")
    longest = max(img.size)
    if longest > 2000:
        scale = 2000 / longest
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    data, mime = buf.getvalue(), "image/png"
    if len(data) > MAX_UPLOAD_BYTES:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        data, mime = buf.getvalue(), "image/jpeg"
    return base64.b64encode(data).decode("ascii"), mime


def call_translate_api(url, img, target_language):
    image_b64, mime = encode_image(img)
    body = json.dumps({"image": image_b64, "mimeType": mime, "targetLanguage": target_language}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("message", "")
        except ValueError:
            detail = ""
        raise RuntimeError(f"Translate API {exc.code}: {detail}".strip()) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Can't reach the translate API ({exc.reason})") from exc


# ------------------------------------------------------------------ overlay
class ScreenTranslator:
    def __init__(self, root, config, copy_text, notify, on_close):
        self.root = root
        self.config = config
        self.copy_text = copy_text
        self.notify = notify
        self.on_close = on_close
        self.win = None

    @property
    def is_open(self):
        return self.win is not None

    def open(self, virtual_left, virtual_top):
        if self.win:
            return
        self.shot = ImageGrab.grab(all_screens=True)
        self.left, self.top = virtual_left, virtual_top
        w, h = self.shot.size
        self.rtl = self.config["translate_to"].strip().lower() in RTL_LANGUAGES
        self.results = queue.Queue()
        self.sel = None
        self.result = None
        self.mode = "lines"

        win = self.win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"{w}x{h}+{virtual_left}+{virtual_top}")
        self.canvas = tk.Canvas(win, width=w, height=h, highlightthickness=0, cursor="crosshair", bg="black")
        self.canvas.pack(fill="both", expand=True)
        self.dark = ImageEnhance.Brightness(self.shot).enhance(0.45)
        self.dark_photo = ImageTk.PhotoImage(self.dark)
        self.canvas.create_image(0, 0, image=self.dark_photo, anchor="nw")
        self.hint = self.canvas.create_text(
            w // 2, 40, fill="white", font=("Segoe UI", 14, "bold"),
            text=f"Drag around the text to translate it to {self.config['translate_to']}  ·  Esc to cancel")

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Control-c>", lambda e: self.copy())
        win.bind("<Tab>", lambda e: self.toggle_mode())
        win.after(50, self._focus)

    def _focus(self):
        if self.win:
            self.win.lift()
            self.win.focus_force()

    # -- selecting
    def on_press(self, event):
        if self.result is not None or self.sel_busy():
            # A translation is on screen: a click outside it closes; inside it does nothing.
            x0, y0, x1, y1 = self.sel
            if not (x0 <= event.x <= x1 and y0 <= event.y <= y1):
                self.close()
            return
        self.start = (event.x, event.y)
        self.canvas.delete("sel")

    def sel_busy(self):
        return self.sel is not None and self.result is None and getattr(self, "busy", False)

    def on_drag(self, event):
        if self.result is not None or self.sel_busy() or not hasattr(self, "start"):
            return
        x0, y0 = self.start
        box = (min(x0, event.x), min(y0, event.y), max(x0, event.x), max(y0, event.y))
        self.canvas.delete("sel")
        if box[2] - box[0] > 2 and box[3] - box[1] > 2:
            self.sel_photo = ImageTk.PhotoImage(rounded_onto(self.shot.crop(box), self.dark.crop(box), box))
            self.canvas.create_image(box[0], box[1], image=self.sel_photo, anchor="nw", tags="sel")
        self.canvas.create_line(*[c for p in rounded_path(box) for c in p], fill="#8b8fff", width=2,
                                tags=("sel", "selrect"))

    def on_release(self, event):
        if self.result is not None or self.sel_busy() or not hasattr(self, "start"):
            return
        x0, y0 = self.start
        box = (min(x0, event.x), min(y0, event.y), max(x0, event.x), max(y0, event.y))
        if box[2] - box[0] < 12 or box[3] - box[1] < 12:
            self.canvas.delete("sel")
            return
        self.sel = box
        self.busy = True
        self.crop = self.shot.crop(box)
        self.canvas.itemconfigure(self.hint, text="Translating…")
        self.start_glow(box)
        threading.Thread(target=self._work, daemon=True).start()
        self.win.after(100, self._check_result)

    # -- translating
    def _work(self):
        try:
            self.results.put(("ok", call_translate_api(self.config["translate_url"], self.crop,
                                                       self.config["translate_to"])))
        except Exception as exc:  # network, API, parsing
            self.results.put(("error", str(exc)))

    def _check_result(self):
        if not self.win:
            return
        try:
            status, payload = self.results.get_nowait()
        except queue.Empty:
            self.win.after(100, self._check_result)
            return
        self.busy = False
        self.stop_glow()
        if status == "error":
            self.notify(payload[:250])
            self.close()
            return
        self.result = payload
        self.mode = "lines" if payload.get("blocks") else "paragraph"
        self.show_result()

    # -- loading: a gradient running around the selection's border
    GLOW_COLORS = ["#5b5fc7", "#8b5cf6", "#ec4899", "#f59e0b", "#22d3ee", "#5b5fc7"]
    GLOW_STEP = 6     # px per border segment
    GLOW_SPEED = 0.012  # fraction of the loop per frame

    @classmethod
    def _glow_palette(cls, n=240):
        def rgb(h):
            return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))
        stops = [rgb(c) for c in cls.GLOW_COLORS]
        out = []
        for k in range(n):
            t = k / n * (len(stops) - 1)
            i, f = int(t), t - int(t)
            a, b = stops[i], stops[min(i + 1, len(stops) - 1)]
            out.append("#%02x%02x%02x" % tuple(int(a[j] + (b[j] - a[j]) * f) for j in range(3)))
        return out

    def start_glow(self, box):
        self.canvas.delete("selrect")
        pts = rounded_path(box, self.GLOW_STEP)
        self.glow_palette = self._glow_palette()
        self.glow_items = [self.canvas.create_line(ax, ay, bx, by, width=3, capstyle="round", tags="glow")
                           for (ax, ay), (bx, by) in zip(pts, pts[1:])]
        self.glow_phase = 0.0
        self._animate_glow()

    def _animate_glow(self):
        if not self.win or not getattr(self, "glow_items", None):
            return
        palette, n = self.glow_palette, len(self.glow_items)
        for i, line in enumerate(self.glow_items):
            k = int(((i / n) - self.glow_phase) % 1.0 * len(palette))
            self.canvas.itemconfigure(line, fill=palette[k])
        self.glow_phase = (self.glow_phase + self.GLOW_SPEED) % 1.0
        self.glow_job = self.win.after(30, self._animate_glow)

    def stop_glow(self):
        if getattr(self, "glow_job", None) and self.win:
            self.win.after_cancel(self.glow_job)
        self.glow_job = None
        self.glow_items = []
        if self.win:
            self.canvas.delete("glow")

    def show_result(self):
        x0, y0, x1, y1 = self.sel
        img = render_translation(self.crop, self.result, self.rtl, self.mode)
        self.result_photo = ImageTk.PhotoImage(rounded_onto(img, self.dark.crop(self.sel), self.sel))
        self.canvas.delete("sel", "toolbar")
        self.canvas.create_image(x0, y0, image=self.result_photo, anchor="nw", tags="sel")
        self.canvas.create_line(*[c for p in rounded_path(self.sel) for c in p], fill="#8b8fff", width=2,
                                tags="sel")
        self.canvas.itemconfigure(self.hint, text="Ctrl+C copy  ·  Tab lines/paragraph  ·  Esc or click outside to close")

        bar = tk.Frame(self.canvas, bg="#2b2b3a")
        style = dict(bg="#2b2b3a", fg="white", activebackground="#5b5fc7", activeforeground="white",
                     relief="flat", padx=10, pady=4, font=("Segoe UI", 10), cursor="hand2")
        tk.Button(bar, text="Copy", command=self.copy, **style).pack(side="left")
        if self.result.get("blocks"):
            tk.Button(bar, text="Paragraph" if self.mode == "lines" else "Lines",
                      command=self.toggle_mode, **style).pack(side="left")
        tk.Button(bar, text="Close", command=self.close, **style).pack(side="left")
        bar_y = y1 + 8 if y1 + 48 < self.shot.height else max(0, y0 - 40)
        self.canvas.create_window(x0, bar_y, window=bar, anchor="nw", tags="toolbar")

    def toggle_mode(self):
        if self.result and self.result.get("blocks"):
            self.mode = "paragraph" if self.mode == "lines" else "lines"
            self.show_result()

    def copy(self):
        if self.result:
            text = self.result.get("full_translation") or "\n".join(
                b["translation"] for b in self.result.get("blocks", []))
            self.copy_text(text)
            self.canvas.itemconfigure(self.hint, text="Copied ✓")

    def close(self):
        if self.win:
            self.win.destroy()
            self.win = None
            self.on_close()
