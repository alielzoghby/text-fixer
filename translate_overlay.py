"""Screen translator: freeze the screen, drag a box around any text, and see the
translation drawn over a blurred copy of that box (like Google Lens / Circle to Search).
"""
import base64
import io
import json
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


def render_translation(crop, result, rtl, mode="lines"):
    """The selection as it looks on screen, with each text block painted over in its own
    background colour and the translation written in the original text colour."""
    w, h = crop.size
    src = crop.convert("RGB")
    blocks = result.get("blocks") or []
    full = result.get("full_translation") or "\n".join(b["translation"] for b in blocks)

    if mode == "lines" and blocks:
        out = src.copy()
        draw = ImageDraw.Draw(out)
        for b in blocks:
            ymin, xmin, ymax, xmax = b["box_2d"]
            x0, y0, x1, y1 = xmin * w / 1000, ymin * h / 1000, xmax * w / 1000, ymax * h / 1000
            lines = max(1, int(b.get("line_count") or 1))
            line_h = (y1 - y0) / lines
            # Detected boxes run a little tighter than the glyphs.
            gy, gx = line_h * 0.45, max(4, line_h * 0.35)
            box = [int(max(0, x0 - gx)), int(max(0, y0 - gy)), int(min(w, x1 + gx)), int(min(h, y1 + gy))]
            bg = _background(src, box)
            fg = _foreground(src, [x0, y0, x1, y1], bg)
            draw.rectangle(box, fill=bg)
            _draw_text(draw, b["translation"], [box[0] + 2, box[1], box[2] - 2, box[3]], rtl,
                       max_size=line_h * 0.78, color=fg)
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
        self.dark_photo = ImageTk.PhotoImage(ImageEnhance.Brightness(self.shot).enhance(0.45))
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
            self.sel_photo = ImageTk.PhotoImage(self.shot.crop(box))
            self.canvas.create_image(box[0], box[1], image=self.sel_photo, anchor="nw", tags="sel")
        self.canvas.create_rectangle(*box, outline="#8b8fff", width=2, tags="sel")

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
        self.canvas.configure(cursor="watch")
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
        self.canvas.configure(cursor="arrow")
        if status == "error":
            self.notify(payload[:250])
            self.close()
            return
        self.result = payload
        self.mode = "lines" if payload.get("blocks") else "paragraph"
        self.show_result()

    def show_result(self):
        x0, y0, x1, y1 = self.sel
        img = render_translation(self.crop, self.result, self.rtl, self.mode)
        self.result_photo = ImageTk.PhotoImage(img)
        self.canvas.delete("sel", "toolbar")
        self.canvas.create_image(x0, y0, image=self.result_photo, anchor="nw", tags="sel")
        self.canvas.create_rectangle(x0, y0, x1, y1, outline="#8b8fff", width=2, tags="sel")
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
