"""用 Pillow 在内存中组合统计卡片，固定 1920 × 1080。"""

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from math import cos, radians, sin
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .data import TokenReport, Usage

ASSETS = Path(__file__).resolve().parents[4] / "assets" / "commands" / "token"
# 同一行从浅到深：缓存命中、未命中输入、输出。灰色只给「其它模型」。
PALETTE = (
    ("#ffbace", "#f77d9e", "#da4774"),
    ("#a0e3d6", "#59c4af", "#239986"),
    ("#ffe19f", "#ffbd55", "#eb8b29"),
)
GRAY = ("#d5d5d5", "#a3a3a3", "#737373")


@dataclass(frozen=True)
class Theme:
    portrait: str
    hue_shift: int = 0
    frame: str = "frame.png"
    # 立绘在底图上的左上角和显示尺寸，单独校准手部与面板上沿的交界。
    portrait_box: tuple[int, int, int, int] = (1127, 10, 726, 581)
    ink: str = "#513746"
    muted: str = "#846476"
    accent: str = "#e85278"
    unit: str = "#bb7386"
    badge: str = "#ffdee5"
    badge_text: str = "#ca4569"
    divider: str = "#f0dee2"
    empty_ring: str = "#f3e8ec"
    palette: tuple[tuple[str, str, str], ...] = PALETTE

    def colors(self, index: int, row: Usage) -> tuple[str, str, str]:
        return GRAY if row.is_other else self.palette[index]


@lru_cache(maxsize=32)
def _frame(name: str) -> Image.Image:
    with Image.open(ASSETS / name) as image:
        return image.convert("RGB")


@lru_cache(maxsize=32)
def _portrait(name: str, width: int, height: int) -> Image.Image:
    with Image.open(ASSETS / name) as image:
        return image.convert("RGBA").resize((width, height), Image.Resampling.LANCZOS)


def _ring(report: TokenReport, theme: Theme) -> Image.Image:
    """按总量划分模型，再在每组内划分用量。白线宽度随小扇区缩减。"""
    scale = 4
    size = 316 * scale
    ring = Image.new("RGB", (size, size), "white")
    pen = ImageDraw.Draw(ring)
    bounds = (0, 0, size - 1, size - 1)
    pen.ellipse(bounds, fill=theme.empty_ring)
    angle = -90.0
    borders = []
    for index, row in enumerate(report.models):
        if not row.total or not report.week_total:
            continue
        light, medium, dark = theme.colors(index, row)
        # 旧记录的输入仍计入模型总量；有部分记录时，用额外的浅色纹理区分未知部分。
        amounts = ((row.cached or 0, light), (row.uncached or 0, medium), (row.unknown, medium), (row.output, dark))
        extent = 360 * row.total / report.week_total
        units = row.prompt + row.output
        if not units:
            amounts = ((row.total, medium),)
            units = row.total
        for part, (amount, color) in enumerate(amounts):
            if not amount:
                continue
            sweep = extent * amount / units
            pen.pieslice(bounds, angle, angle + sweep, fill=color)
            if part == 2 and row.cached is not None:
                mask = Image.new("L", ring.size)
                ImageDraw.Draw(mask).pieslice(bounds, angle, angle + sweep, fill=255)
                _stripes(ring, mask, scale)
            borders.append((angle, sweep, index))
            angle += sweep
    center = size // 2
    if len(borders) > 1:
        for i, (start, width, group) in enumerate(borders):
            _, prev_width, prev_group = borders[i - 1]
            gap = min(6 if group != prev_group else 1.7, min(width, prev_width) * 0.8)
            if gap * scale >= 1:
                a = radians(start)
                pen.line((center, center, center + size * cos(a), center + size * sin(a)),
                         fill="white", width=round(gap * scale))
    edge = 50 * scale
    pen.ellipse((edge, edge, size - 1 - edge, size - 1 - edge), fill="white")
    return ring.resize((316, 316), Image.Resampling.LANCZOS)


def _stripes(image: Image.Image, mask: Image.Image, scale: int) -> None:
    pattern = Image.new("L", image.size)
    pen = ImageDraw.Draw(pattern)
    for x in range(-image.height, image.width, 9 * scale):
        pen.line((x, image.height, x + image.height, 0), fill=165, width=3 * scale)
    pattern.paste(0, mask=mask.point(lambda p: 255 - p))
    image.paste("white", (0, 0, *image.size), pattern)


class _Card:
    def __init__(self, theme: Theme):
        self.theme = theme
        self.image = _frame(theme.frame).copy()
        self.pen = ImageDraw.Draw(self.image)
        self.fonts = {}

    def font(self, size: int) -> ImageFont.FreeTypeFont:
        if size not in self.fonts:
            self.fonts[size] = ImageFont.truetype(ASSETS / "Xiaolai-Regular.ttf", size)
        return self.fonts[size]

    def text(self, x, y, value, size, color=None, *, align="l", width=None, bold=0):
        """按字形实际边界垂直居中，宽度超限时缩小字号，避免覆盖相邻列。"""
        font = self.font(size)
        if width and (length := font.getlength(value)) > width:
            size = max(1, int(size * width / length))
            font = self.font(size)
            while font.getlength(value) > width and size > 1:
                size -= 1
                font = self.font(size)
        left, top, right, bottom = font.getbbox(value)
        length = right - left
        x -= {"l": 0, "m": length / 2, "r": length}[align]
        self.pen.text((round(x - left), round(y - (top + bottom) / 2)), value, font=font,
                      fill=color or self.theme.ink, stroke_width=bold)
        return x + length

    def summary(self, kind: str, target: int, usage: Usage):
        theme = self.theme
        self.text(98, 100, "Token 消耗统计", 57, bold=1)
        self.text(634, 101, f"{kind}  {target}", 31, theme.muted, width=414)
        self.text(153, 204, "近 30 天合计", 34, theme.muted)
        end = self.text(95, 312, f"{usage.total:,}", 129, theme.accent, width=820, bold=2)
        self.text(end + 26, 339, "Tokens", 41, theme.unit)

        self.text(147, 415, "缓存命中", 30, theme.muted)
        self.text(608, 415, "未命中输入" if usage.cached is not None else "输入合计", 30, theme.muted)
        self.text(939, 415, "输出", 30, theme.muted)
        if usage.cached is None:
            self.text(101, 472, "未记录", 40, theme.muted)
        else:
            end = self.text(100, 472, f"{usage.cached:,}", 47, width=241)
            self.pen.rounded_rectangle((end + 17, 450, end + 148, 495), radius=23, fill=theme.badge)
            self.text(end + 82, 472, f"{usage.hit_rate:.1f}%", 27, theme.badge_text, align="m")
            if usage.unknown:
                self.text(101, 521, f"另有 {usage.unknown:,} 个输入 Token 未记录缓存状态，命中率仅按已记录部分计算", 22, theme.muted, width=970)
        inputs = usage.uncached if usage.cached is not None else usage.prompt
        self.text(562, 472, f"{inputs:,}", 47, width=254)
        self.text(892, 472, f"{usage.output:,}", 47, width=214)

    def swatch(self, x, y, color, striped=False):
        self.pen.rounded_rectangle((x, y - 10, x + 20, y + 10), 5, fill=color)
        if striped:
            for dx in (0, 7):
                self.pen.line((x + 2 + dx, y + 8, x + 12 + dx, y - 8), fill="white", width=2)

    def breakdown(self, report: TokenReport):
        theme = self.theme
        self.text(290, 625, "近 7 天模型分布", 38, align="m")
        self.image.paste(_ring(report, theme), (132, 671))
        self.text(290, 814, f"{report.week_total:,}", 42, align="m", width=191)
        self.text(290, 859, "Tokens", 26, theme.muted, align="m")

        rows = report.models
        all_missing = bool(rows) and all(row.cached is None for row in rows)
        mixed = not all_missing and any(row.unknown for row in rows)
        heading = "输入合计" if all_missing else "输入明细" if mixed else "未命中输入"
        self.text(546, 640, "模型", 30, theme.muted)
        for x, label in ((904, "占比"), (1080, "合计"), (1296, "缓存命中"), (1515, heading), (1726, "输出")):
            self.text(x, 640, label, 30, theme.muted, align="m")
        if not rows:
            self.text(1163, 826, "近 7 天暂无记录", 36, theme.muted, align="m")
            return

        height = 316 / len(rows)
        for i, row in enumerate(rows):
            y = round(676 + (i + 0.5) * height)
            if i:
                for x in range(512, 1810, 10):
                    self.pen.line((x, y - height / 2, x + 5, y - height / 2), theme.divider, 2)
            light, medium, dark = theme.colors(i, row)
            self.model_name(row.model, y)
            self.text(936, y, f"{row.share:.1f}%", 33, align="r", width=110)
            self.text(1113, y, f"{row.total:,}", 33, align="r", width=153)
            if row.cached is None:
                self.text(1296, y, "未记录", 29, theme.muted, align="m")
            else:
                self.swatch(1162, y, light)
                self.text(1318, y, f"{row.cached:,}", 32, align="r", width=126)
                self.text(1403, y, f"{row.hit_rate:.1f}%", 26, theme.muted, align="r", width=76)
            if mixed:
                self.input_detail(row, y, medium)
            else:
                self.swatch(1456, y, medium)
                inputs = row.prompt if all_missing else row.uncached
                self.text(1591, y, f"{inputs:,}", 32, align="r", width=108)
            self.swatch(1645, y, dark)
            self.text(1780, y, f"{row.output:,}", 32, align="r", width=108)

    def model_name(self, model: str, y: int):
        """长模型名拆成两行，保留用于区分版本的后缀。"""
        name = " ".join(model.split()) or "未知模型"
        if len(name) > 42:
            name = name[:20] + "…" + name[-20:]
        if self.font(23).getlength(name) <= 270:
            self.text(546, y, name, 32, width=270)
            return
        mid = len(name) // 2
        breaks = [i + 1 for i, char in enumerate(name) if char in "-/:_ " and abs(i + 1 - mid) <= 4]
        split = min(breaks, key=lambda i: abs(i - mid), default=mid)
        self.text(546, y - 15, name[:split], 24, width=270)
        self.text(546, y + 15, name[split:], 24, width=270)

    def input_detail(self, row: Usage, y: int, color: str):
        """同一周有新旧记录时，不把未知的输入量算成未命中。"""
        partial = row.cached is not None and row.unknown > 0
        if row.cached is not None:
            ypos = y - 16 if partial else y
            self.swatch(1430, ypos, color)
            self.text(1460, ypos, "未命中", 21, self.theme.muted)
            self.text(1614, ypos, f"{row.uncached:,}", 25, align="r", width=88)
        if row.cached is None or row.unknown:
            ypos = y + 16 if partial else y
            self.swatch(1430, ypos, color, striped=partial)
            self.text(1460, ypos, "未知" if partial else "合计", 21, self.theme.muted)
            self.text(1614, ypos, f"{row.unknown:,}", 25, align="r", width=88)


def render_report(theme: Theme, target_kind: str, target_id: int, report: TokenReport) -> bytes:
    card = _Card(theme)
    card.summary(target_kind, target_id, report.period)
    card.breakdown(report)
    image = card.image
    if theme.hue_shift:
        h, s, v = image.convert("HSV").split()
        h = h.point([(i + round(theme.hue_shift * 255 / 360)) % 256 for i in range(256)])
        image = Image.merge("HSV", (h, s, v)).convert("RGB")
    x, y, width, height = theme.portrait_box
    sprite = _portrait(theme.portrait, width, height)
    image.paste(sprite, (x, y), sprite)
    output = BytesIO()
    image.save(output, "PNG", compress_level=4)
    return output.getvalue()
