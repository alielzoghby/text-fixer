"""Screen translator: freeze the screen, drag a box around any text, and see the
translation drawn over a blurred copy of that box (like Google Lens / Circle to Search).
"""
import base64
import hashlib
import io
import math
import queue
import threading
import tkinter as tk
from collections import OrderedDict

import arabic_reshaper
from bidi.algorithm import get_display
from api_client import post_json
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


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _locate(src, seed, window, max_lines, claimed):
    """Gemini's boxes are only roughly placed. Starting from one, find where the text
    really is: up to `max_lines` rows of pixels near it that stand out from the background,
    skipping rows another block already took. Returns (box, glyph_height) or None."""
    sx0, sy0, sx1, sy1 = seed
    wx0, wy0, wx1, wy1 = window
    bg = _background(src, seed)
    x0, x1 = max(wx0, sx0), min(wx1, sx1)
    runs = [r for r in _ink_runs(src, bg, x0, x1, wy0, wy1)
            if not any(_overlaps([x0, r[0], x1, r[1]], c) for c in claimed)]
    if not runs:
        return None

    def distance(r):  # 0 when the run touches the seed, else the vertical gap to it
        return max(0, sy0 - r[1], r[0] - sy1)

    lo = hi = min(range(len(runs)), key=lambda i: (distance(runs[i]), -(min(runs[i][1], sy1) - max(runs[i][0], sy0))))
    glyph = runs[lo][1] - runs[lo][0]
    gap_max = max(3, glyph * 0.9)  # line spacing inside a paragraph; bigger gaps = next block
    while hi - lo + 1 < max_lines:
        up = lo > 0 and runs[lo][0] - runs[lo - 1][1] <= gap_max
        down = hi < len(runs) - 1 and runs[hi + 1][0] - runs[hi][1] <= gap_max
        if not (up or down):
            break
        if up and (not down or distance(runs[lo - 1]) < distance(runs[hi + 1])):
            lo -= 1
        else:
            hi += 1
    y0, y1 = runs[lo][0], runs[hi][1]
    glyph = max(r[1] - r[0] for r in runs[lo:hi + 1])  # the tallest line carries ascenders + descenders
    px = src.load()
    cols = [x for x in range(wx0, wx1) if any(_dist(px[x, y], bg) > INK for y in range(y0, y1, 2))]
    if not cols:
        return None
    return [cols[0], y0, cols[-1] + 1, y1], glyph


def _row_backgrounds(src, x0, x1, reach=20):
    """The colour text sits on, for every row: the most common colour in a band of rows
    around it. A single row can be mostly glyph (bold, dense text); a band rarely is."""
    px = src.load()
    rows = []  # per row: {bucket: [count, r, g, b]}
    for y in range(src.height):
        counts = {}
        for x in range(x0, x1, 2):
            c = px[x, y]
            e = counts.setdefault((c[0] // 16, c[1] // 16, c[2] // 16), [0, 0, 0, 0])
            e[0] += 1
            e[1] += c[0]
            e[2] += c[1]
            e[3] += c[2]
        rows.append(counts)
    out = []
    for y in range(src.height):
        band = {}
        for counts in rows[max(0, y - reach):y + reach + 1]:
            for k, e in counts.items():
                t = band.setdefault(k, [0, 0, 0, 0])
                for i in range(4):
                    t[i] += e[i]
        n, r, g, b = max(band.values(), key=lambda e: e[0]) if band else (1, 255, 255, 255)
        out.append((r // n, g // n, b // n))
    return out


def _text_rows(src, x0, x1, row_bg):
    """Runs of rows [start, end) holding text, top to bottom."""
    px = src.load()
    ink_rows = [any(_dist(px[x, y], row_bg[y]) > INK for x in range(x0, x1, 2)) for y in range(src.height)]
    runs, start = [], None
    for y, ink in enumerate(ink_rows + [False]):
        if ink and start is None:
            start = y
        elif not ink and start is not None:
            if runs and start - runs[-1][1] <= 2:
                runs[-1][1] = y  # dots/accents split from their line
            else:
                runs.append([start, y])
            start = None
    return [r for r in runs if r[1] - r[0] >= 3]


def _fit_drift(seeds, centres, pitch):
    """Gemini's y coordinates are off by a scale and an offset: find the (a, b) that best
    maps seed centres onto real line centres (y_real = a * y_gemini + b). Candidates come
    from pinning a top seed and a bottom seed to some pair of real lines."""
    import bisect
    seed_c = [(sd[1] + sd[3]) / 2 for sd in seeds]
    cap = 2 * pitch

    def cost(a, b):
        total = 0.0
        for sc in seed_c:
            y = a * sc + b
            k = bisect.bisect_left(centres, y)
            total += min(min(abs(y - centres[m]) for m in (k - 1, k) if 0 <= m < len(centres)), cap)
        return total

    best, best_cost = (1.0, 0.0), cost(1.0, 0.0)
    tops = sorted(set(range(min(2, len(seed_c)))))
    bottoms = sorted(set(range(max(0, len(seed_c) - 2), len(seed_c))))
    for i1 in tops:
        for i2 in bottoms:
            span = seed_c[i2] - seed_c[i1]
            for j1, r1 in enumerate(centres):
                if span < pitch:  # one block only: shift, no scale
                    cands = [(1.0, r1 - seed_c[i1])]
                else:
                    cands = [((r2 - r1) / span, r1 - (r2 - r1) / span * seed_c[i1])
                             for r2 in centres[j1 + 1:] if 0.75 <= (r2 - r1) / span <= 1.3]
                for a, b in cands:
                    c = cost(a, b)
                    if c < best_cost - 1e-9:
                        best, best_cost = (a, b), c
    return best


def _align(runs, intervals, counts, pitch):
    """Give every text row to a block, in order, so rows sit inside (or next to) their
    block's corrected position and each block gets about `line_count` rows. A row may stay
    unassigned only when it's far from every block (an icon row, a different message)."""
    R, B = len(runs), len(intervals)
    INF = float("inf")

    def dist(j, i):
        c = (runs[j][0] + runs[j][1]) / 2
        lo, hi = intervals[i]
        return max(0, lo - c, c - hi) / pitch

    SKIP_ROW, EMPTY_BLOCK, COUNT_OFF = 2.5, 1.0, 0.6
    K = max(counts) + 4
    empty = [0.0]  # empty[n] = cost of leaving blocks 0..n-1 without rows
    for c in counts:
        empty.append(empty[-1] + EMPTY_BLOCK * c)
    # state: (block i, rows k given to it so far) -> (cost, back-pointer)
    prev = {(-1, 0): (0.0, None)}
    history = []
    for j in range(R):
        cur = {}
        for (i, k), (cost, _) in prev.items():
            # leave row j unassigned
            key = (i, k)
            c = cost + SKIP_ROW
            if c < cur.get(key, (INF,))[0]:
                cur[key] = (c, (i, k, "skip"))
            # same block, one more row
            if i >= 0 and k < K:
                c = cost + dist(j, i) + (COUNT_OFF if k + 1 > counts[i] else 0)
                if c < cur.get((i, k + 1), (INF,))[0]:
                    cur[(i, k + 1)] = (c, (i, k, "same"))
            # move on to a later block (blocks in between get no rows)
            done = 0.0 if i < 0 else COUNT_OFF * max(0, counts[i] - k)
            for n in range(i + 1, B):
                c = cost + done + (empty[n] - empty[i + 1]) + dist(j, n)
                if c < cur.get((n, 1), (INF,))[0]:
                    cur[(n, 1)] = (c, (i, k, "next"))
        history.append(cur)
        prev = cur

    def closing(i, k):
        tail = 0.0 if i < 0 else COUNT_OFF * max(0, counts[i] - k)
        return tail + (empty[B] - empty[i + 1])

    (i, k), _ = min(prev.items(), key=lambda kv: kv[1][0] + closing(*kv[0]))
    owner = [None] * R
    for j in range(R - 1, -1, -1):
        cost, (pi, pk, how) = history[j][(i, k)]
        if how != "skip":
            owner[j] = i
        i, k = pi, pk
    return owner


def _sequential(src, blocks, seeds):
    """Find every line of text in the picture and give each one to a block: Gemini's
    coordinates are corrected for drift first, then rows are matched to blocks in order.
    Returns None for side-by-side columns or when no text rows are found."""
    for a in range(len(seeds)):
        for b in range(a + 1, len(seeds)):
            sa, sb = seeds[a], seeds[b]
            overlap = min(sa[3], sb[3]) - max(sa[1], sb[1])
            if overlap > 0.5 * min(sa[3] - sa[1], sb[3] - sb[1]) and (sa[2] <= sb[0] or sb[2] <= sa[0]):
                return None  # two blocks side by side
    order = sorted(range(len(blocks)), key=lambda i: (seeds[i][1] + seeds[i][3]) / 2)
    blocks = [blocks[i] for i in order]
    seeds = [seeds[i] for i in order]
    counts = [max(1, int(b.get("line_count") or 1)) for b in blocks]

    x0 = max(0, min(sd[0] for sd in seeds) - 4)
    x1 = src.width  # Gemini's boxes stop short on the right too: search to the edge
    row_bg = _row_backgrounds(src, x0, x1)
    runs = _text_rows(src, x0, x1, row_bg)
    if not runs:
        return None
    centres = [(r[0] + r[1]) / 2 for r in runs]
    gaps = sorted(b - a for a, b in zip(centres, centres[1:])) or [runs[0][1] - runs[0][0] + 4]
    pitch = max(4.0, gaps[len(gaps) // 2])

    a_, b_ = _fit_drift(seeds, centres, pitch)
    intervals = [(a_ * sd[1] + b_, a_ * sd[3] + b_) for sd in seeds]
    owner = _align(runs, intervals, counts, pitch)

    px = src.load()
    found = []
    for i, (blk, seed) in enumerate(zip(blocks, seeds)):
        mine = [runs[j] for j in range(len(runs)) if owner[j] == i]
        if not mine:
            lo, hi = intervals[i]
            box = [seed[0], int(max(0, lo)), seed[2], int(min(src.height, hi))]
            glyph = max(8, (box[3] - box[1]) / counts[i] * 0.75)
        else:
            y0, y1 = mine[0][0], mine[-1][1]
            glyph = max(r[1] - r[0] for r in mine)
            cols = [x for x in range(x0, x1)
                    if any(_dist(px[x, y], row_bg[y]) > INK for y in range(y0, y1))]
            if not cols:
                continue
            # Keep the text: start at the ink nearest the block and stop at a gap wider than
            # about a character (a panel edge or an icon further right is not the text).
            start = min(range(len(cols)), key=lambda q: max(0, seed[0] - cols[q], cols[q] - seed[2]))
            left = right = start
            while left > 0 and cols[left] - cols[left - 1] <= 1.2 * glyph:
                left -= 1
            while right < len(cols) - 1 and cols[right + 1] - cols[right] <= 1.2 * glyph:
                right += 1
            box = [cols[left], y0, cols[right] + 1, y1]
        bg = _background(src, box)
        found.append({"box": box, "glyph": glyph, "bg": bg,
                      "fg": _foreground(src, box, bg), "text": blk["translation"]})
    return found


def render_translation(crop, result, rtl, mode="lines"):
    """The selection as it looks on screen, with each text block painted over in its own
    background colour and the translation written in the original text colour and size."""
    w, h = crop.size
    src = crop.convert("RGB")
    blocks = result.get("blocks") or []
    full = result.get("full_translation") or "\n".join(b["translation"] for b in blocks)

    if mode == "lines" and blocks:
        seeds = []
        for b in blocks:
            ymin, xmin, ymax, xmax = b["box_2d"]
            seeds.append([int(xmin * w / 1000), int(ymin * h / 1000), int(xmax * w / 1000), int(ymax * h / 1000)])
        order = sorted(range(len(blocks)), key=lambda i: seeds[i][1])

        # 1. Where each block's text really is; a row of text belongs to one block only.
        found = _sequential(src, blocks, seeds)
        claimed = []
        for rank, i in enumerate(order if found is None else []):
            seed, b = seeds[i], blocks[i]
            lines = max(1, int(b.get("line_count") or 1))
            top = seeds[order[rank - 1]][1] if rank > 0 else 0
            bottom = seeds[order[rank + 1]][3] if rank + 1 < len(order) else h
            margin = int(w * 0.08)
            window = [max(0, seed[0] - margin), max(0, min(top, seed[1])),
                      min(w, seed[2] + margin), min(h, max(bottom, seed[3]))]
            hit = _locate(src, seed, window, lines, claimed)
            if hit:
                box, glyph = hit
            else:
                box, glyph = seed, (seed[3] - seed[1]) / lines * 0.75
            claimed.append(box)
            bg = _background(src, box)
            found = found or []
            found.append({"box": box, "glyph": glyph, "bg": bg, "fg": _foreground(src, box, bg),
                          "text": b["translation"]})

        def neighbours(f, above):
            """Vertical limit set by the nearest other block in the same columns."""
            x0, y0, x1, y1 = f["box"]
            limit = 0 if above else h
            for g in found:
                gx0, gy0, gx1, gy1 = g["box"]
                if g is f or gx1 <= x0 or gx0 >= x1:
                    continue
                if above and gy1 <= y0:
                    limit = max(limit, gy1)
                if not above and gy0 >= y1:
                    limit = min(limit, gy0)
            return limit

        # 2. Cover each block's original text, never reaching past halfway to a neighbour.
        out = src.copy()
        draw = ImageDraw.Draw(out)
        for f in found:
            x0, y0, x1, y1 = f["box"]
            pad = max(2, int(f["glyph"] * 0.35))
            up, down = neighbours(f, True), neighbours(f, False)
            f["cover"] = [max(0, x0 - pad), int(max(up + (y0 - up) / 2, y0 - pad)),
                          min(w, x1 + pad), int(min(down - (down - y1) / 2, y1 + pad))]
            f["room_bottom"] = int(min(h, down - (down - y1) / 2))
            draw.rectangle(f["cover"], fill=f["bg"])

        # 3. Lay the translations out: blocks starting at the same x share one right edge
        #    (RTL) so a list stays aligned; a long translation shrinks rather than spill over.
        for f in found:
            cx0, cy0, cx1, cy1 = f["cover"]
            column_right = max(g["cover"][2] for g in found if abs(g["cover"][0] - cx0) <= w * 0.03)
            right = max(cx1, column_right) if rtl else cx1
            width = right - cx0 - 4
            height = max(cy1, f["room_bottom"]) - cy0
            font, text_lines, line_h = _fit(f["text"], width, height, rtl, max(9, int(f["glyph"] * 1.05)), min_size=8)
            used = cy0 + len(text_lines) * line_h
            draw.rectangle([cx0, cy0, right, min(max(cy1, used), max(cy1, f["room_bottom"]))], fill=f["bg"])
            f["layout"] = (font, text_lines, line_h, right)

        for f in found:
            font, text_lines, line_h, right = f["layout"]
            cx0, cy0, cx1, cy1 = f["cover"]
            y = cy0 + max(0, (cy1 - cy0 - len(text_lines) * line_h) // 2)
            for line in text_lines:
                visual = _visual(line, rtl)
                x = right - 2 - font.getlength(visual) if rtl else cx0 + 2
                draw.text((x, y), visual, font=font, fill=f["fg"])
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
def encode_image(img, max_side=2000):
    img = img.convert("RGB")
    longest = max(img.size)
    if longest > max_side:
        scale = max_side / longest
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    data, mime = buf.getvalue(), "image/png"
    if len(data) > MAX_UPLOAD_BYTES:
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        data, mime = buf.getvalue(), "image/jpeg"
    return base64.b64encode(data).decode("ascii"), mime


# The same picture, language and model again -> answer from memory (no wait, no quota).
_cache = OrderedDict()
CACHE_SIZE = 20


def call_translate_api(url, img, target_language, model=None, max_side=2000):
    image_b64, mime = encode_image(img, max_side)
    key = hashlib.sha256(f"{target_language}|{model}|{mime}|{image_b64}".encode()).hexdigest()
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    payload = {"image": image_b64, "mimeType": mime, "targetLanguage": target_language}
    if model:
        payload["model"] = model
    result = post_json(url, payload)
    _cache[key] = result
    if len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return result


# ------------------------------------------------------------------ overlay
class ScreenTranslator:
    def __init__(self, root, config, copy_text, notify, on_close, on_result=None):
        self.root = root
        self.config = config
        self.copy_text = copy_text
        self.notify = notify
        self.on_close = on_close
        self.on_result = on_result  # called with each answer (history, fallback notice)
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
                                                       self.config["translate_to"],
                                                       self.config.get("image_model"),
                                                       int(self.config.get("image_max_side") or 2000))))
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
        if self.on_result:
            self.on_result(payload)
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
