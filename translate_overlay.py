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


def _draw_text(draw, text, box, rtl, max_size, backdrop=False):
    x0, y0, x1, y1 = box
    width, height = max(1, x1 - x0), max(1, y1 - y0)
    font, lines, line_h = _fit(text, width, height, rtl, max_size)
    y = y0 + max(0, (height - len(lines) * line_h) // 2)
    if backdrop:  # a white label hugging the text, anchored to the reading side
        text_w = max(font.getlength(_visual(l, rtl)) for l in lines)
        pad = max(3, line_h // 6)
        bx0, bx1 = (x1 - text_w, x1) if rtl else (x0, x0 + text_w)
        draw.rounded_rectangle([bx0 - pad, y - pad // 2, bx1 + pad, y + len(lines) * line_h + pad // 2],
                               radius=pad, fill=(255, 255, 255, 235))
    for line in lines:
        visual = _visual(line, rtl)
        w = font.getlength(visual)
        x = x1 - w if rtl else x0
        draw.text((x, y), visual, font=font, fill=(20, 20, 30, 255))
        y += line_h


def render_translation(crop, result, rtl, mode="lines"):
    """Blurred, lightened copy of the selection with the translation drawn on it."""
    w, h = crop.size
    base = crop.convert("RGB").filter(ImageFilter.GaussianBlur(max(4, min(w, h) / 40)))
    base = Image.blend(base, Image.new("RGB", base.size, (255, 255, 255)), 0.72).convert("RGBA")
    draw = ImageDraw.Draw(base)

    blocks = result.get("blocks") or []
    full = result.get("full_translation") or "\n".join(b["translation"] for b in blocks)

    if mode == "lines" and blocks:
        for b in blocks:
            ymin, xmin, ymax, xmax = b["box_2d"]
            x0, y0, x1, y1 = xmin * w / 1000, ymin * h / 1000, xmax * w / 1000, ymax * h / 1000
            # Detected boxes run tighter than the glyphs: give each line ~35% more height.
            grow = (y1 - y0) * 0.35
            box = [int(x0), int(max(0, y0 - grow)), int(x1), int(min(h, y1 + grow))]
            _draw_text(draw, b["translation"], box, rtl, max_size=(box[3] - box[1]) * 0.72, backdrop=True)
    elif full:
        pad = max(8, min(w, h) // 20)
        _draw_text(draw, full, [pad, pad, w - pad, h - pad], rtl, max_size=min(36, h / 3))
    else:
        _draw_text(draw, "No text found", [8, 8, w - 8, h - 8], False, max_size=min(28, h / 3))
    return base.convert("RGB")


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
