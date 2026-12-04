"""Draws the Rewind cards (1080x1350 PNGs) from a RewindData."""

import asyncio
import colorsys
import logging
import math
import random
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from services.rewind_service import MONTH_ABBR, MONTH_NAMES, RewindData, week_start

logger = logging.getLogger("lastfm_collage_bot.rewind_cards")

W, H = 1080, 1350
FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
GOLD = (255, 220, 150)
ICE = (160, 230, 255)
MAX_CONCURRENT_DOWNLOADS = 6


# --- fonts ---


@dataclass(frozen=True)
class FontSpec:
    size: int
    weight: str = "Bold"
    display: bool = False


def _script(text: str) -> str:
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
            return "kr"
    if any(ord(ch) >= 0x2E80 for ch in text):
        return "jp"
    return "latin"


@lru_cache(maxsize=256)
def _load(script: str, size: int, weight: str, display: bool) -> ImageFont.FreeTypeFont:
    if script == "kr":
        return ImageFont.truetype(str(FONT_DIR / "NotoSansKR-Bold.otf"), size)
    if script == "jp":
        return ImageFont.truetype(str(FONT_DIR / "NotoSansJP-Bold.otf"), size)
    if display:
        weight = "Bold" if weight not in ("Medium",) else "Medium"
        return ImageFont.truetype(str(FONT_DIR / f"InterDisplay-{weight}.otf"), size)
    return ImageFont.truetype(str(FONT_DIR / f"Inter-{weight}.otf"), size)


def font_for(text: str, spec: FontSpec) -> ImageFont.FreeTypeFont:
    return _load(_script(text), spec.size, spec.weight, spec.display)


def F(size: int, weight: str = "Bold") -> FontSpec:
    return FontSpec(size, weight)


def FD(size: int, weight: str = "Bold") -> FontSpec:
    return FontSpec(size, weight, display=True)


def text(d: ImageDraw.ImageDraw, xy, s: str, spec: FontSpec, fill, **kw) -> None:
    d.text(xy, s, font=font_for(s, spec), fill=fill, **kw)


def fit(d: ImageDraw.ImageDraw, s: str, spec: FontSpec, max_w: float, min_size: int = 20) -> tuple[str, FontSpec]:
    """Shrink the font until the text fits, then truncate with an ellipsis."""
    size = spec.size
    while size > min_size and d.textlength(s, font=font_for(s, FontSpec(size, spec.weight, spec.display))) > max_w:
        size -= 2
    out = FontSpec(size, spec.weight, spec.display)
    if d.textlength(s, font=font_for(s, out)) > max_w:
        while s and d.textlength(s + "…", font=font_for(s, out)) > max_w:
            s = s[:-1]
        s = s.rstrip() + "…"
    return s, out


def fit_text(d, xy, s: str, spec: FontSpec, max_w: float, fill, min_size: int = 20, **kw) -> None:
    s, spec = fit(d, s, spec, max_w, min_size)
    text(d, xy, s, spec, fill, **kw)


# --- drawing helpers ---


def rgb(h, s, v):
    return tuple(int(c * 255) for c in colorsys.hsv_to_rgb(h % 1, s, v))


def background(h1: float, h2: float) -> Image.Image:
    im = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(im)
    a, b = rgb(h1, 0.75, 0.35), rgb(h2, 0.8, 0.12)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(a[i] * (1 - t) + b[i] * t) for i in range(3)))
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    od.ellipse([W - 520, -200, W + 250, 560], fill=rgb(h1 + 0.08, 0.7, 0.9) + (110,))
    od.ellipse([-300, H - 500, 420, H + 250], fill=rgb(h2 - 0.05, 0.7, 0.8) + (90,))
    ov = ov.filter(ImageFilter.GaussianBlur(120))
    im.paste(ov, (0, 0), ov)
    return im


def placeholder_tile(seed: int, size: int) -> Image.Image:
    r = random.Random(seed)
    h = r.random()
    im = Image.new("RGB", (size, size), rgb(h, 0.6, 0.5))
    d = ImageDraw.Draw(im)
    for _ in range(5):
        x, y = r.randint(-size // 2, size), r.randint(-size // 2, size)
        s = r.randint(size // 3, size)
        d.ellipse([x, y, x + s, y + s], fill=rgb(h + r.uniform(-0.15, 0.15), r.uniform(0.4, 0.9), r.uniform(0.3, 1)))
    return im.filter(ImageFilter.GaussianBlur(2))


def rr(im: Image.Image, box, radius: int, fill) -> None:
    ImageDraw.Draw(im, "RGBA").rounded_rectangle(box, radius, fill=fill)


def _round_mask(size: tuple[int, int], radius: int) -> Image.Image:
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius, fill=255)
    return m


def header(d, title: str, sub: Optional[str], year: int) -> None:
    text(d, (72, 70), f"REWIND {year}", F(30), (255, 255, 255, 180))
    text(d, (72, 112), title, FD(76), "white")
    if sub:
        fit_text(d, (72, 205), sub, F(34, "Medium"), W - 144, (255, 255, 255, 200))


def footer(d, n: int, total: int) -> None:
    text(d, (72, H - 80), "last-collage bot", F(26, "Medium"), (255, 255, 255, 140))
    text(d, (W - 72, H - 80), f"{n} / {total}", F(26, "Medium"), (255, 255, 255, 140), anchor="ra")


def pct(v: float) -> str:
    return "<1%" if v < 1 else f"{v:.0f}%"


def plays(n: int) -> str:
    return f"{n:,} play" + ("" if n == 1 else "s")


def human(v: float) -> str:
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.0f}K"
    return f"{v:.0f}"


# --- images ---


def url_variants(url: str) -> list[str]:
    """Last.fm sometimes 404s one size or extension of an image that exists in others."""
    from services.collage_service import SIZE_PATTERN

    if not SIZE_PATTERN.search(url):
        return [url]
    big = SIZE_PATTERN.sub(r"\g<1>500x500\2", url)
    other_ext = url[:-4] + (".png" if url.endswith(".jpg") else ".jpg") if url[-4:] in (".jpg", ".png") else url
    small = SIZE_PATTERN.sub(r"\g<1>174s\2", url)
    out = []
    for u in (big, url, other_ext, small):
        if u not in out:
            out.append(u)
    return out


async def download_images(session, urls: set[str]) -> dict[str, Image.Image]:
    from services.collage_service import _fetch_image_bytes

    sem = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
    out: dict[str, Image.Image] = {}

    async def one(url: str):
        async with sem:
            for candidate in url_variants(url):
                try:
                    data = await _fetch_image_bytes(session, candidate)
                    if data:
                        out[url] = Image.open(BytesIO(data)).convert("RGB")
                        return
                except Exception as e:
                    logger.warning(f"Rewind image failed {candidate}: {e}")
            logger.warning(f"Rewind image unavailable in any size: {url}")

    await asyncio.gather(*(one(u) for u in urls if u))
    return out


def image_urls(data: RewindData) -> set[str]:
    items = [*data.mega, data.anthem, *data.top_artists, data.patient_zero, data.unlikely, data.deepest,
             *data.time_capsule, *data.pass_it_on]
    urls = {getattr(i, "img", None) for i in items if i is not None}
    urls |= {m.avatar_url for m in data.members}
    return {u for u in urls if u}


# --- cards ---


class CardRenderer:
    def __init__(self, data: RewindData, images: dict[str, Image.Image]):
        self.data = data
        self.images = images
        self.names = [m.display_name for m in data.members]
        n = len(self.names)
        self.colors = [rgb(i / n + 0.02, 0.55, 1) for i in range(n)]

    # helpers that need state

    def art(self, canvas: Image.Image, url: Optional[str], xy, size: int, seed: int = 0, radius: Optional[int] = None) -> None:
        src = self.images.get(url) if url else None
        tile = ImageOps.fit(src, (size, size), Image.LANCZOS) if src else placeholder_tile(seed, size)
        canvas.paste(tile, (int(xy[0]), int(xy[1])), _round_mask((size, size), radius if radius is not None else max(4, size // 14)))

    def avatar(self, canvas: Image.Image, x, y, i: int, r: int = 34) -> None:
        d = ImageDraw.Draw(canvas, "RGBA")
        src = self.images.get(self.data.members[i].avatar_url or "")
        if src:
            a = ImageOps.fit(src, (2 * r, 2 * r), Image.LANCZOS)
            m = Image.new("L", (2 * r, 2 * r), 0)
            ImageDraw.Draw(m).ellipse([0, 0, 2 * r - 1, 2 * r - 1], fill=255)
            canvas.paste(a, (int(x - r), int(y - r)), m)
            d.ellipse([x - r, y - r, x + r, y + r], outline=self.colors[i], width=max(2, r // 9))
        else:
            d.ellipse([x - r, y - r, x + r, y + r], fill=self.colors[i], outline="white", width=max(2, r // 9))
            initials = self.names[i][:2] or "?"
            text(d, (x, y), initials, FD(max(10, int(r * 0.75))), (30, 10, 40), anchor="mm")

    def new(self, h1, h2, title, sub):
        im = background(h1, h2)
        d = ImageDraw.Draw(im, "RGBA")
        header(d, title, sub, self.data.year)
        return im, d

    # the cards; each returns an image or None when the data doesn't support it

    def mega_collage(self):
        data = self.data
        if len(data.mega) < 9:
            return None
        cols = 7 if len(data.mega) >= 49 else int(math.sqrt(len(data.mega)))
        albums = data.mega[: cols * cols]
        im, d = self.new(0.9, 0.75, f"The {data.year} mega collage", f"{len(albums)} albums that defined our year")
        gap = 8
        side = (7 * 112 + 6 * 8 - (cols - 1) * gap) // cols
        gw = cols * side + (cols - 1) * gap
        ox, oy = (W - gw) // 2, 280
        badge = max(12, side // 7)
        for k, a in enumerate(albums):
            r, c = divmod(k, cols)
            x, y = ox + c * (side + gap), oy + r * (side + gap)
            self.art(im, a.img, (x, y), side, k, radius=6)
            self.avatar(im, x + side - badge - 4, y + side - badge - 4, a.owner, r=badge)
        d = ImageDraw.Draw(im, "RGBA")
        yb = oy + gw + 30
        rr(im, (60, yb, W - 60, yb + 120), 26, (0, 0, 0, 80))
        text(d, (W / 2, yb + 22), "ALBUMS EACH OF US PUT IN", F(22), GOLD, anchor="mt")
        n = len(self.names)
        step = (W - 200) / n
        for i in range(n):
            x = 130 + i * step
            self.avatar(im, x, yb + 78, i, r=22)
            text(d, (x + 30, yb + 78), str(sum(1 for a in albums if a.owner == i)), F(26), "white", anchor="lm")
        return im

    def whos_in_sync(self):
        data, names, n = self.data, self.names, len(self.names)
        im, d = self.new(0.66, 0.75, "Who's in sync", "Every pair, side by side")
        mx = max(max(r) for r in data.matrix) or 1
        cell = min(104, int(700 / n))
        ox, oy = W - 60 - n * cell, 330
        du = data.duo
        for i, nm in enumerate(names):
            fit_text(d, (ox - 20, oy + i * cell + cell / 2), nm, F(28, "SemiBold"), ox - 90, "white", anchor="rm")
            self.avatar(im, ox + i * cell + cell / 2, oy - 40, i, r=min(26, cell // 3))
            for j in range(n):
                x, y = ox + j * cell, oy + i * cell
                if i == j:
                    rr(im, (x + 5, y + 5, x + cell - 5, y + cell - 5), 16, (255, 255, 255, 18))
                    continue
                v = data.matrix[i][j]
                alpha = int(30 + 225 * (v / mx) ** 0.8)
                hot = {i, j} == {du.a, du.b}
                rr(im, (x + 5, y + 5, x + cell - 5, y + cell - 5), 16, (255, 200, 90, alpha) if hot else (140, 170, 255, alpha))
                text(d, (x + cell / 2, y + cell / 2), pct(v), F(26 if cell > 90 else max(14, cell // 4)),
                     (30, 10, 40) if alpha > 170 else "white", anchor="mm")
        by = oy + n * cell + 30
        rr(im, (60, by, W - 60, by + 170), 28, (255, 200, 90, 60))
        text(d, (96, by + 22), "DUO OF THE YEAR", F(26), GOLD)
        fit_text(d, (96, by + 60), f"{names[du.a]} & {names[du.b]}, {pct(du.score)} in sync", FD(50), W - 200, "white")
        if du.reasons:
            fit_text(d, (96, by + 122), "Bonded over " + ", ".join(du.reasons[:3]), F(28, "Medium"), W - 200, (255, 255, 255, 210))
        return im

    def taste_web(self):
        data, names, n = self.data, self.names, len(self.names)
        if n < 3:
            return None
        im, d = self.new(0.7, 0.8, "The taste web", "Thicker line, closer taste")
        mx = max(max(r) for r in data.matrix) or 1
        cx, cy, R = W / 2, 680, 320
        pos = [(cx + R * math.sin(2 * math.pi * i / n), cy - R * math.cos(2 * math.pi * i / n)) for i in range(n)]
        pairs = sorted(((data.matrix[i][j], i, j) for i in range(n) for j in range(i + 1, n)))
        for v, i, j in pairs:
            if v < mx * 0.15:
                continue
            alpha = int(60 + 190 * v / mx)
            d.line([pos[i], pos[j]], fill=(255, 210, 120, alpha) if v == mx else (170, 200, 255, alpha), width=max(2, int(20 * v / mx)))
        for i, (x, y) in enumerate(pos):
            self.avatar(im, x, y, i, r=56)
            s, spec = fit(d, names[i], F(26, "SemiBold"), 230)
            tw = d.textlength(s, font=font_for(s, spec))
            rr(im, (x - tw / 2 - 14, y + 66, x + tw / 2 + 14, y + 104), 19, (10, 5, 30, 190))
            text(d, (x, y + 85), s, spec, "white", anchor="mm")
        rr(im, (60, 1110, W / 2 - 15, 1240), 26, (0, 0, 0, 70))
        rr(im, (W / 2 + 15, 1110, W - 60, 1240), 26, (0, 0, 0, 70))
        text(d, (92, 1132), "THE GLUE", F(24), GOLD)
        fit_text(d, (92, 1168), names[data.glue], FD(40), W / 2 - 140, "white")
        text(d, (W / 2 + 47, 1132), "THE WILD CARD", F(24), ICE)
        fit_text(d, (W / 2 + 47, 1168), names[data.wild_card], FD(40), W / 2 - 140, "white")
        return im

    def group_favorites(self):
        data, n = self.data, len(self.names)
        an = data.anthem
        if an is None and not data.top_artists:
            return None
        im, d = self.new(0.02, 0.92, "Group favorites", "What the most of us kept coming back to")
        if an:
            rr(im, (60, 280, W - 60, 620), 32, (255, 200, 90, 55))
            self.art(im, an.img, (90, 310), 280, 1)
            text(d, (400, 320), "ANTHEM OF THE YEAR", F(26), GOLD)
            fit_text(d, (400, 362), an.track, FD(56), W - 480, "white")
            fit_text(d, (402, 432), an.artist, F(32, "Medium"), W - 480, (255, 255, 255, 210))
            step = min(62, (W - 120 - 425) / max(1, len(an.listeners)))
            for k, i in enumerate(an.listeners):
                self.avatar(im, 425 + k * step, 520, i, r=min(26, int(step / 2) - 2))
            text(d, (402, 566), f"{len(an.listeners)} of {n} of us  ·  {an.plays:,} plays combined", F(26, "SemiBold"), (255, 255, 255, 200))
        text(d, (72, 660), "TOP ARTISTS", F(26), GOLD)
        y = 710
        for k, a in enumerate(data.top_artists):
            rr(im, (60, y, W - 60, y + 90), 22, (255, 255, 255, 26))
            text(d, (92, y + 45), str(k + 1), FD(40), GOLD, anchor="lm")
            self.art(im, a.img, (140, y + 12), 66, k + 70)
            right = f"{a.listeners} of us · {a.plays:,} plays"
            rw = d.textlength(right, font=font_for(right, F(26, "Medium")))
            fit_text(d, (226, y + 45), a.name, FD(38), W - 92 - rw - 250, "white", anchor="lm")
            text(d, (W - 92, y + 45), right, F(26, "Medium"), (255, 255, 255, 200), anchor="rm")
            y += 104
        return im

    def mainstream_meter(self):
        data, names, n = self.data, self.names, len(self.names)
        if not any(data.mainstream):
            return None
        im, d = self.new(0.55, 0.68, "Mainstream meter", "Median Last.fm listeners of each of our top 20 artists")
        xl, top, bot = 300, 330, 1170
        text(d, (xl, top - 30), "THE CHARTS", F(26), GOLD, anchor="mb")
        text(d, (xl, bot + 30), "DEEP CUTS", F(26), ICE, anchor="mt")
        for t in range(top, bot, 4):
            a = (t - top) / (bot - top)
            c = tuple(int(x) for x in (255 * (1 - a) + 120 * a, 210 * (1 - a) + 220 * a, 120 * (1 - a) + 255 * a))
            d.line([(xl - 6, t), (xl + 6, t)], fill=c)
        order = sorted(range(n), key=lambda i: -data.mainstream[i])
        for k, i in enumerate(order):
            y = top + 40 + k * (bot - top - 80) / max(1, n - 1)
            d.line([(xl, y), (xl + 70, y)], fill=(255, 255, 255, 120), width=3)
            self.avatar(im, xl + 110, y, i, r=32)
            fit_text(d, (xl + 165, y - 18), names[i], FD(40), W - xl - 225, "white", anchor="lm")
            text(d, (xl + 165, y + 22), f"{human(data.mainstream[i])} listeners", F(24, "Medium"), (255, 255, 255, 180), anchor="lm")
        text(d, (72, top + 40), "Most\npopular", F(28, "SemiBold"), (255, 255, 255, 150), spacing=6)
        text(d, (72, bot - 100), "Most\nunderground", F(28, "SemiBold"), (255, 255, 255, 150), spacing=6)
        return im

    def patient_zero(self):
        data, names = self.data, self.names
        pz, ts = data.patient_zero, data.trendsetter
        if pz is None and ts is None:
            return None
        im, d = self.new(0.33, 0.5, "Patient zero", "How one artist spread through the group")
        if pz:
            self.art(im, pz.img, (72, 290), 220, 5)
            fit_text(d, (320, 320), pz.artist, FD(60), W - 400, "white")
            def day(week, short=False):
                dt = week_start(data.year, week)
                return f"{MONTH_ABBR[dt.month - 1]} {dt.day}" if short else f"{MONTH_NAMES[dt.month - 1]} {dt.day}"

            last = pz.followers[-1][0]
            fit_text(d, (320, 400), f"Started with {names[pz.zero]} the week of {day(pz.week)}.", F(32, "Medium"), W - 400, (255, 255, 255, 210))
            fit_text(d, (320, 445), f"By {day(last)}, {len(pz.followers) + 1} of us were in.", F(32, "Medium"), W - 400, (255, 255, 255, 210))
            steps = [(pz.week, pz.zero)] + list(pz.followers)
            lx, top = 150, 600
            step = min(105, 400 / max(1, len(steps) - 1))
            d.line([(lx, top), (lx, top + step * (len(steps) - 1))], fill=(255, 255, 255, 90), width=6)
            for k, (w, i) in enumerate(steps):
                yy = top + k * step
                self.avatar(im, lx, yy, i, r=min(28, int(step / 2) - 2))
                text(d, (lx + 52, yy), day(w, short=True), F(28), GOLD, anchor="lm")
                label = names[i] + (" (patient zero)" if k == 0 else " caught it")
                fit_text(d, (lx + 190, yy), label, FD(42, "Medium"), W - lx - 250, "white", anchor="lm")
        if ts:
            rr(im, (60, 1060, W - 60, 1235), 28, (0, 0, 0, 70))
            self.avatar(im, 140, 1147, ts.who, r=46)
            text(d, (212, 1086), "TRENDSETTER OF THE YEAR", F(24), GOLD)
            noun = "artist" if len(ts.artists) == 1 else "artists"
            fit_text(d, (212, 1122), f"{names[ts.who]} got us into {len(ts.artists)} {noun} first", FD(40), W - 290, "white")
            more = ", and more" if len(ts.artists) > 4 else ""
            fit_text(d, (212, 1180), ", ".join(ts.artists[:4]) + more, F(26, "Medium"), W - 290, (255, 255, 255, 200))
        return im

    def unlikely_overlap(self):
        u, names = self.data.unlikely, self.names
        if u is None:
            return None
        im, d = self.new(0.02, 0.08, "Unlikely overlap", "Two of our least in-sync people agree on one thing")
        self.avatar(im, 240, 430, u.a, r=90)
        self.avatar(im, W - 240, 430, u.b, r=90)
        fit_text(d, (240, 545), names[u.a], FD(40), 400, "white", anchor="mt")
        fit_text(d, (W - 240, 545), names[u.b], FD(40), 400, "white", anchor="mt")
        d.line([(350, 430), (W - 350, 430)], fill=(255, 255, 255, 80), width=4)
        rr(im, (W / 2 - 100, 395, W / 2 + 100, 465), 35, (0, 0, 0, 120))
        text(d, (W / 2, 430), f"{pct(u.score)} in sync", F(26), "white", anchor="mm")
        self.art(im, u.img, (W / 2 - 190, 640), 380, 321)
        title = f"“{u.title}”" if u.kind == "track" else u.title
        fit_text(d, (W / 2, 1080), title, FD(64), W - 140, "white", anchor="mm")
        if u.kind == "track":
            fit_text(d, (W / 2, 1145), u.artist, F(36, "Medium"), W - 140, (255, 255, 255, 200), anchor="mm")
        fit_text(d, (W / 2, 1210), f"{names[u.a]} {plays(u.plays_a)}  ·  {names[u.b]} {plays(u.plays_b)}",
                 F(30, "SemiBold"), W - 140, GOLD, anchor="mm")
        return im

    def deepest_cut(self):
        dc, names = self.data.deepest, self.names
        if dc is None:
            return None
        im, d = self.new(0.75, 0.85, "Deepest cut", "The most obscure artist one of us loved")
        self.art(im, dc.img, (72, 300), 520, 555)
        fit_text(d, (72, 860), dc.artist, FD(88), W - 144, "white")
        text(d, (76, 975), f"Only {dc.listeners:,} listeners on all of Last.fm", F(36, "Medium"), (255, 255, 255, 210))
        rr(im, (60, 1060, W - 60, 1230), 28, (0, 0, 0, 80))
        self.avatar(im, 150, 1145, dc.who, r=50)
        fit_text(d, (230, 1100), f"{names[dc.who]} played them", F(30, "Medium"), W - 320, (255, 255, 255, 190))
        text(d, (230, 1140), f"{dc.plays:,} times", FD(60), GOLD)
        return im

    def time_capsule(self):
        tc = self.data.time_capsule
        if sum(1 for t in tc if t) < 3:
            return None
        im, d = self.new(0.48, 0.62, "Time capsule", "The group's top song, month by month")
        cw, ch = (W - 120 - 2 * 24) // 3, 200
        for k, s in enumerate(tc):
            c, r = k % 3, k // 3
            x, y = 60 + c * (cw + 24), 290 + r * (ch + 22)
            rr(im, (x, y, x + cw, y + ch), 22, (255, 255, 255, 28))
            if not s:
                text(d, (x + 18, y + 30), MONTH_ABBR[k], F(26), (255, 255, 255, 90))
                continue
            self.art(im, s.img, (x + 18, y + 18), 96, k + 500)
            text(d, (x + 130, y + 30), MONTH_ABBR[k], F(26), GOLD)
            text(d, (x + 130, y + 66), f"{s.listeners} of us", F(22, "Medium"), (255, 255, 255, 170))
            fit_text(d, (x + 18, y + 130), s.track, FD(30), cw - 36, "white", min_size=22)
            fit_text(d, (x + 18, y + 166), s.artist, F(22, "Medium"), cw - 36, (255, 255, 255, 180), min_size=18)
        return im

    def pass_it_on(self):
        pio, names = self.data.pass_it_on, self.names
        if not pio:
            return None
        im, d = self.new(0.12, 0.98, "Pass it on", "One song each of us played that nobody else did")
        rowh = min(118, int((1190 - 290) / len(pio)) - 12)
        y = 290
        for k, p in enumerate(pio):
            rr(im, (60, y, W - 60, y + rowh), 24, (255, 255, 255, 26))
            self.avatar(im, 120, y + rowh / 2, p.who, r=min(34, rowh // 2 - 8))
            isz = rowh - 28
            self.art(im, p.img, (176, y + 14), isz, k + 900)
            tx = 176 + isz + 24
            fit_text(d, (tx, y + rowh / 2 - 6), p.track, FD(36), W - tx - 210, "white", anchor="ls")
            fit_text(d, (tx, y + rowh / 2 + 8), f"{p.artist}  ·  picked by {names[p.who]}", F(22, "Medium"), W - tx - 210,
                     (255, 255, 255, 180), anchor="lt")
            text(d, (W - 92, y + rowh / 2), plays(p.plays), F(26, "SemiBold"), GOLD, anchor="rm")
            y += rowh + 12
        text(d, (72, 1220), "Links in the message below", F(26, "Medium"), (255, 255, 255, 170))
        return im


# Posting order. Slug, renderer method.
CARD_ORDER: list[tuple[str, Callable]] = [
    ("mega_collage", CardRenderer.mega_collage),
    ("whos_in_sync", CardRenderer.whos_in_sync),
    ("taste_web", CardRenderer.taste_web),
    ("group_favorites", CardRenderer.group_favorites),
    ("mainstream_meter", CardRenderer.mainstream_meter),
    ("patient_zero", CardRenderer.patient_zero),
    ("unlikely_overlap", CardRenderer.unlikely_overlap),
    ("deepest_cut", CardRenderer.deepest_cut),
    ("time_capsule", CardRenderer.time_capsule),
    ("pass_it_on", CardRenderer.pass_it_on),
]


@dataclass
class Card:
    slug: str
    png: bytes


def render_cards(data: RewindData, images: dict[str, Image.Image]) -> list[Card]:
    """Render every card the data supports, numbered in posting order."""
    renderer = CardRenderer(data, images)
    drawn = []
    for slug, method in CARD_ORDER:
        try:
            im = method(renderer)
        except Exception:
            logger.error(f"Rewind card {slug} failed", exc_info=True)
            im = None
        if im is not None:
            drawn.append((slug, im))
    cards = []
    for k, (slug, im) in enumerate(drawn, start=1):
        footer(ImageDraw.Draw(im, "RGBA"), k, len(drawn))
        buf = BytesIO()
        im.save(buf, format="PNG", optimize=True)
        cards.append(Card(slug, buf.getvalue()))
    return cards
