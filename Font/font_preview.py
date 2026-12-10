#!/usr/bin/env python3
"""批量为文件夹中的 TTF / OTF 字体生成精美的预览图片。Python 3.10+。

依赖安装：
    python3 -m pip install Pillow

基本用法（直接读取下方配置区的默认设置）：
    python3 Font/font_preview.py

命令行覆盖目录或常用参数：
    python3 Font/font_preview.py ./fonts
    python3 Font/font_preview.py ./fonts ./previews
    python3 Font/font_preview.py ./fonts ./previews --theme dark --width 1920 --height 1080
    python3 Font/font_preview.py ./fonts --title-size 84 --sample-size 48 --format webp
    python3 Font/font_preview.py ./fonts --text "自定义预览文本 123456"

图片版式：
    圆角卡片（带柔和阴影，可选极简无边框模式）
    ├─ 顶部：字体名称（大字号，单独配置）+ 右侧格式标签（TTF/OTF）与辅助信息
    ├─ 中部：分隔横线（默认细线 + 左侧主题色短条，可切换纯线/虚线）
    └─ 主体：样例文本（支持中英文混排自动换行、避头尾标点、超长自动适配）

说明：
    - 仅依赖 Pillow，字体内部中英文名称和字符覆盖范围由纯 Python 直接解析 OpenType 表获取。
    - 遇到英文字体渲染中文行时，默认自动跳过缺失字符的行并在右上角标注「仅西文」，避免满屏 □□□ 豆腐块。
    - 输出目录位于输入目录内部时，递归扫描会自动跳过输出目录；同名不同后缀（如 Foo.ttf 和 Foo.otf）自动区分文件名。
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:
    raise SystemExit("缺少 Pillow，请先执行：python3 -m pip install Pillow")


# =============================================================================
# 配置区：按需修改（部分常用项也支持命令行参数覆盖）
# =============================================================================

# --- 路径与扫描 ---
INPUT_DIR = "./fonts"              # 输入字体文件夹（相对路径基于本脚本所在目录）
OUTPUT_DIR = ""                    # 输出图片文件夹（相对路径基于本脚本所在目录；留空 "" 则输出到「输入目录/previews」）
RECURSIVE = True                   # 是否递归扫描子文件夹（输出会保留相同的子目录结构）
FONT_EXTENSIONS = {".ttf", ".otf"} # 扫描的字体后缀（如需支持集合字体可加入 ".ttc"）

# --- 输出图片 ---
IMAGE_WIDTH = 1600                 # 图片宽度（像素）
IMAGE_HEIGHT = 1000                # 图片高度（像素）；设为 0 表示按内容自动计算高度
OUTPUT_FORMAT = "png"              # 输出格式：png（推荐，文字最锐利）/ webp / jpg
IMAGE_QUALITY = 95                 # jpg / webp 压缩质量（1-100），png 忽略此项

# --- 字体名称与样例文本 ---
TITLE_SOURCE = "auto"              # 标题名称来源："auto"（优先内部中文名→英文名→文件名）/ "filename" / "font_name"
TITLE_USE_TARGET_FONT = True       # 标题是否使用当前字体渲染（缺字时自动回退到系统字体）
TITLE_FONT_SIZE = 76               # 字体名称字号（像素；超宽时会自动微调缩小）
SAMPLE_FONT_SIZE = 38              # 样例文本字号（像素）
MIN_SAMPLE_FONT_SIZE = 20          # 固定高度下文本溢出时，自动缩小允许的下限字号
LINE_SPACING = 1.55                # 样例文本行距倍数（相对字号）
PARAGRAPH_SPACING = 0.65           # 空行段落间距倍数（相对字号）
OVERFLOW_MODE = "shrink"           # 文本超出固定高度时："shrink"（自动缩小字号）/ "expand"（拉高图片）/ "clip"（截断并加省略号）
SKIP_UNSUPPORTED_LINES = True      # 字体缺少某行字符（如英文字体遇到中文行）时自动跳过该行，避免 □□□

SAMPLE_TEXT_ZH = """\
永和九年，岁在癸丑，暮春之初，会于会稽山阴之兰亭。
落霞与孤鹜齐飞，秋水共长天一色。「山高月小，水落石出！」

南国之秋，当然也是有它的特异的地方的，比如廿四桥的明月，钱塘江的秋潮，普陀山的凉雾，荔枝湾的残荷等等，可是色彩不浓，回味不永。比起北国的秋来，正像是黄酒之与白干，稀饭之与馍馍，鲈鱼之与大蟹，黄犬之与骆驼。秋天，这北国的秋天，若留得住的话，我愿把寿命的三分之二折去，换得一个三分之一的零头。

The quick brown fox jumps over the lazy dog.
ABCDEFGHIJKLMNOPQRSTUVWXYZ
abcdefghijklmnopqrstuvwxyz
0123456789  !@#$%&*()+-=/:;,.?"""

SAMPLE_TEXT_EN = """\
But thy eternal summer shall not fade,
Nor lose possession of that fair thou ow'st,
Nor shall death brag thou wander'st in his shade,
When in eternal lines to time thou grow'st,
So long as men can breathe, or eyes can see,
So long lives this, and this gives life to thee.

The quick brown fox jumps over the lazy dog.
ABCDEFGHIJKLMNOPQRSTUVWXYZ
abcdefghijklmnopqrstuvwxyz
0123456789  !@#$%&*()+-=/:;,.?"""

SAMPLE_TEXT = SAMPLE_TEXT_EN

# --- 外观与排版设计 ---
# 内置主题：
#   "paper"   - 暖纸白卡片 + 柔和阴影 + 砖红点缀（默认，样本册质感）
#   "dark"    - 深夜墨卡片 + 暖金点缀（暗色展示风格）
#   "minimal" - 纯白无边框极简风格
THEME = "minimal"
SHOW_CARD_FRAME = None             # 是否显示圆角卡片与阴影：None 跟随主题，或手动设为 True / False
SHOW_METADATA = True               # 是否显示格式标签（TTF/OTF）及文件名、字号等辅助信息
DIVIDER_STYLE = "accent"           # 分隔横线样式："accent"（细线+左侧点缀短条）/ "solid"（纯横线）/ "dashed"（虚线）
UI_FONT_PATH = None                # 辅助文字（标签/文件名/缺字回退）所用字体路径（相对路径基于本脚本所在目录）；None 自动查找系统无衬线字体

# 可选颜色覆盖：填十六进制色值如 "#FFFFFF"；保持 None 则使用 THEME 预设配色
BG_COLOR = None                    # 外层画布背景色
CARD_COLOR = None                  # 卡片内部背景色
CARD_BORDER_COLOR = None           # 卡片边框颜色
TITLE_COLOR = None                 # 字体名称颜色
TEXT_COLOR = None                  # 样例文本颜色
MUTED_COLOR = None                 # 辅助文字颜色（文件名、字号等）
DIVIDER_COLOR = None               # 分隔横线颜色
ACCENT_COLOR = None                # 主题点缀色（分隔线左侧高亮短条）


# =============================================================================
# 内部常量与主题预设
# =============================================================================

SCRIPT_DIR = Path(__file__).resolve().parent
LANCZOS = getattr(Image, "Resampling", Image).LANCZOS
FORMAT_INFO = {
    "png": ("PNG", ".png"),
    "webp": ("WEBP", ".webp"),
    "jpg": ("JPEG", ".jpg"),
    "jpeg": ("JPEG", ".jpg"),
}

THEMES: dict[str, dict[str, object]] = {
    "paper": {
        "show_card": True,
        "bg": "#EFECE6",
        "card": "#FCFBF8",
        "border": "#E3DDD3",
        "shadow": "#1E1912",
        "shadow_alpha": 24,
        "title": "#1C1B18",
        "text": "#262420",
        "muted": "#7A746A",
        "divider": "#DFD9CE",
        "accent": "#B85C38",
        "badge_bg": "#F2EEE7",
        "badge_border": "#E3DDD3",
        "badge_text": "#6B655B",
    },
    "dark": {
        "show_card": True,
        "bg": "#111317",
        "card": "#1A1D23",
        "border": "#2B2F3A",
        "shadow": "#000000",
        "shadow_alpha": 70,
        "title": "#F4F2EC",
        "text": "#E6E3DC",
        "muted": "#8C919E",
        "divider": "#2D313C",
        "accent": "#D4A373",
        "badge_bg": "#242832",
        "badge_border": "#343947",
        "badge_text": "#AEB4C2",
    },
    "minimal": {
        "show_card": False,
        "bg": "#FFFFFF",
        "card": "#FFFFFF",
        "border": "#E5E5E5",
        "shadow": "#000000",
        "shadow_alpha": 0,
        "title": "#141414",
        "text": "#222222",
        "muted": "#767676",
        "divider": "#E4E4E4",
        "accent": "#141414",
        "badge_bg": "#F4F4F4",
        "badge_border": "#E4E4E4",
        "badge_text": "#595959",
    },
}

CJK_PROBE_CHARS = "的一是不了人我在有他这为之大来以个中上们"
REGULAR_STYLES = {"regular", "normal", "book", "roman", "常规", "常规体", "标准", "标准体"}
PLACEHOLDER_NAMES = {"", "untitled", "unknown", "newfont", "new font", "font", "none"}
TOKEN_RE = re.compile(r"\s+|[A-Za-z0-9][A-Za-z0-9_.'’:/+-]*|.")
NO_START_CHARS = set("，。！？；：、）】》」』”’·…—.,!?;:)]}%‰")
NO_END_CHARS = set("（【《「『“‘([{")

_UI_FONT_CACHE: dict[tuple[str | None, int], ImageFont.ImageFont] = {}
_RESOLVED_UI_FONT: tuple[str | None, bool] | None = None
_WARNED_MISSING_UI_FONT = False


@dataclass(frozen=True)
class ThemePalette:
    show_card: bool
    bg: tuple[int, int, int]
    card: tuple[int, int, int]
    border: tuple[int, int, int]
    shadow: tuple[int, int, int]
    shadow_alpha: int
    title: tuple[int, int, int]
    text: tuple[int, int, int]
    muted: tuple[int, int, int]
    divider: tuple[int, int, int]
    accent: tuple[int, int, int]
    badge_bg: tuple[int, int, int]
    badge_border: tuple[int, int, int]
    badge_text: tuple[int, int, int]


@dataclass
class RenderConfig:
    width: int
    height: int
    output_format: str
    image_quality: int
    title_source: str
    title_use_target_font: bool
    title_font_size: int
    sample_font_size: int
    min_sample_font_size: int
    line_spacing: float
    paragraph_spacing: float
    overflow_mode: str
    skip_unsupported_lines: bool
    sample_text: str
    divider_style: str
    show_metadata: bool
    palette: ThemePalette
    ui_font_path: str | None


@dataclass
class FontMetadata:
    zh_name: str | None = None
    en_name: str | None = None
    family: str | None = None
    style: str | None = None
    cmap_ranges: list[tuple[int, int]] = field(default_factory=list)
    _range_starts: list[int] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self._range_starts = [start for start, _ in self.cmap_ranges]

    def has_codepoint(self, codepoint: int) -> bool:
        if not self.cmap_ranges:
            return True
        idx = bisect_right(self._range_starts, codepoint) - 1
        return idx >= 0 and codepoint <= self.cmap_ranges[idx][1]

    def supports_text(self, text: str, min_ratio: float = 1.0) -> bool:
        if not self.cmap_ranges:
            return True
        chars = [ch for ch in text if not ch.isspace()]
        if not chars:
            return True
        hits = sum(1 for ch in chars if self.has_codepoint(ord(ch)))
        return (hits / len(chars)) >= min_ratio

    def supports_cjk(self) -> bool | None:
        if not self.cmap_ranges:
            return None
        hits = sum(1 for ch in CJK_PROBE_CHARS if self.has_codepoint(ord(ch)))
        return hits >= len(CJK_PROBE_CHARS) // 2


@dataclass
class MeasuredBlock:
    font: ImageFont.ImageFont
    font_size: int
    lines: list[tuple[int, str]]  # (relative_y, text)
    min_top: int
    max_bottom: int
    left_overhang: int
    truncated: bool = False

    @property
    def total_height(self) -> int:
        if not self.lines:
            return 0
        return max(1, self.max_bottom - self.min_top)


# =============================================================================
# 颜色与系统 UI 字体工具
# =============================================================================

def parse_hex_color(value: str) -> tuple[int, int, int]:
    raw = value.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in raw):
        raise ValueError(f"无效的颜色值：{value!r}（请使用如 #FCFBF8 格式）")
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


def build_palette(theme_name: str) -> ThemePalette:
    key = theme_name.strip().lower()
    if key not in THEMES:
        supported = ", ".join(sorted(THEMES))
        raise ValueError(f"不支持的主题 {theme_name!r}，可选：{supported}")
    preset = THEMES[key]

    def pick(override: str | None, field_name: str) -> tuple[int, int, int]:
        return parse_hex_color(override if override is not None else str(preset[field_name]))

    show_card = bool(preset["show_card"]) if SHOW_CARD_FRAME is None else bool(SHOW_CARD_FRAME)
    return ThemePalette(
        show_card=show_card,
        bg=pick(BG_COLOR, "bg"),
        card=pick(CARD_COLOR, "card"),
        border=pick(CARD_BORDER_COLOR, "border"),
        shadow=parse_hex_color(str(preset["shadow"])),
        shadow_alpha=int(preset["shadow_alpha"]),
        title=pick(TITLE_COLOR, "title"),
        text=pick(TEXT_COLOR, "text"),
        muted=pick(MUTED_COLOR, "muted"),
        divider=pick(DIVIDER_COLOR, "divider"),
        accent=pick(ACCENT_COLOR, "accent"),
        badge_bg=parse_hex_color(str(preset["badge_bg"])),
        badge_border=parse_hex_color(str(preset["badge_border"])),
        badge_text=parse_hex_color(str(preset["badge_text"])),
    )


def resolve_config_path(raw: str | Path) -> Path:
    """将配置区中的相对路径按脚本所在目录解析；绝对路径和 ~ 路径保持原样。"""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path(os.path.normpath(SCRIPT_DIR / path))
    return path


def _probe_ui_font_cjk(path: str) -> bool:
    meta = read_font_metadata(Path(path))
    supported = meta.supports_cjk()
    return bool(supported)


def resolve_system_ui_font(explicit_path: str | None) -> tuple[str | None, bool]:
    """返回 (系统 UI 字体路径, 是否支持中文)。"""
    global _RESOLVED_UI_FONT, _WARNED_MISSING_UI_FONT
    if explicit_path:
        path = resolve_config_path(explicit_path)
        if path.is_file():
            resolved = str(path)
            return resolved, _probe_ui_font_cjk(resolved)
        if not _WARNED_MISSING_UI_FONT:
            print(f"[警告] 指定的 UI_FONT_PATH 不存在，将自动查找系统字体：{path}", file=sys.stderr)
            _WARNED_MISSING_UI_FONT = True

    if _RESOLVED_UI_FONT is not None:
        return _RESOLVED_UI_FONT

    candidates = [
        # macOS（优先带中文的无衬线）
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        # Windows
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyh.ttf",
        "C:/Windows/Fonts/simhei.ttf",
        # Linux 常见 CJK 无衬线路径
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # 纯西文兜底
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
    ]

    fallback_latin: str | None = None
    for candidate in candidates:
        if not os.path.isfile(candidate):
            continue
        if _probe_ui_font_cjk(candidate):
            _RESOLVED_UI_FONT = (candidate, True)
            return _RESOLVED_UI_FONT
        if fallback_latin is None:
            fallback_latin = candidate

    # Linux 兜底：若系统有 fontconfig，优先查询支持中文的无衬线字体
    if shutil.which("fc-match"):
        for query in ("sans-serif:lang=zh", "sans-serif"):
            try:
                out = subprocess.run(
                    ["fc-match", "-f", "%{file}", query],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                ).stdout.strip()
                if out and os.path.isfile(out):
                    if _probe_ui_font_cjk(out):
                        _RESOLVED_UI_FONT = (out, True)
                        return _RESOLVED_UI_FONT
                    if fallback_latin is None:
                        fallback_latin = out
            except OSError:
                break

    _RESOLVED_UI_FONT = (fallback_latin, False)
    return _RESOLVED_UI_FONT


def load_ui_font(size: int, explicit_path: str | None) -> tuple[ImageFont.ImageFont, bool]:
    size = max(10, int(size))
    ui_path, supports_cjk = resolve_system_ui_font(explicit_path)
    cache_key = (ui_path, size)
    if cache_key in _UI_FONT_CACHE:
        return _UI_FONT_CACHE[cache_key], supports_cjk

    font: ImageFont.ImageFont
    if ui_path:
        try:
            font = ImageFont.truetype(ui_path, size=size)
            _UI_FONT_CACHE[cache_key] = font
            return font, supports_cjk
        except OSError:
            pass

    try:
        font = ImageFont.load_default(size=size)
    except TypeError:
        font = ImageFont.load_default()
    _UI_FONT_CACHE[cache_key] = font
    return font, False


# =============================================================================
# OpenType / TrueType 纯 Python 元数据与字符集解析（仅读取 name 与 cmap 表）
# =============================================================================

def _clean_font_string(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.replace("\x00", "")).strip()
    if not cleaned or "\ufffd" in cleaned:
        return ""
    if any(ord(ch) < 32 for ch in cleaned):
        return ""
    return cleaned


def _decode_name_record(platform_id: int, encoding_id: int, raw: bytes) -> str:
    try:
        if platform_id == 3 and encoding_id in (0, 1, 10):
            return _clean_font_string(raw.decode("utf-16-be", errors="ignore"))
        if platform_id == 0:
            return _clean_font_string(raw.decode("utf-16-be", errors="ignore"))
        if platform_id == 1:
            codec = {0: "mac_roman", 25: "gb18030", 2: "big5"}.get(encoding_id)
            if codec:
                return _clean_font_string(raw.decode(codec, errors="ignore"))
    except (LookupError, UnicodeDecodeError):
        return ""
    return ""


def _classify_name_bucket(platform_id: int, language_id: int) -> str:
    if (platform_id == 3 and language_id in (0x0804, 0x1004)) or (
        platform_id == 1 and language_id == 33
    ):
        return "zh_cn"
    if (platform_id == 3 and language_id in (0x0404, 0x0C04, 0x1404)) or (
        platform_id == 1 and language_id == 19
    ):
        return "zh_tw"
    if (platform_id == 3 and language_id == 0x0409) or platform_id == 0 or (
        platform_id == 1 and language_id == 0
    ):
        return "en"
    return "other"


def _compose_display_name(records: dict[int, str]) -> str | None:
    full = records.get(4, "")
    if full and full.lower() not in PLACEHOLDER_NAMES:
        return full
    family = records.get(16) or records.get(1) or ""
    style = records.get(17) or records.get(2) or ""
    if not family or family.lower() in PLACEHOLDER_NAMES:
        return None
    if not style or style.lower() in REGULAR_STYLES or family.lower().endswith(style.lower()):
        return family
    return f"{family} {style}"


def _parse_name_table(data: bytes) -> tuple[str | None, str | None, str | None, str | None]:
    if len(data) < 6:
        return None, None, None, None
    _, count, string_offset = struct.unpack_from(">HHH", data, 0)
    if string_offset > len(data):
        return None, None, None, None

    buckets: dict[str, dict[int, str]] = {"zh_cn": {}, "zh_tw": {}, "en": {}, "other": {}}
    max_records = min(count, (len(data) - 6) // 12)
    for idx in range(max_records):
        platform_id, encoding_id, language_id, name_id, length, offset = struct.unpack_from(
            ">HHHHHH", data, 6 + idx * 12
        )
        if name_id not in (1, 2, 4, 16, 17) or length == 0:
            continue
        start = string_offset + offset
        end = start + length
        if end > len(data):
            continue
        decoded = _decode_name_record(platform_id, encoding_id, data[start:end])
        if not decoded:
            continue
        bucket = _classify_name_bucket(platform_id, language_id)
        # 同 bucket 内优先保留 Windows / Unicode 记录，不被 Mac 覆盖
        if name_id not in buckets[bucket] or platform_id in (3, 0):
            buckets[bucket][name_id] = decoded

    zh_name = _compose_display_name(buckets["zh_cn"]) or _compose_display_name(buckets["zh_tw"])
    en_name = _compose_display_name(buckets["en"]) or _compose_display_name(buckets["other"])

    family = (
        buckets["zh_cn"].get(16)
        or buckets["zh_cn"].get(1)
        or buckets["zh_tw"].get(16)
        or buckets["zh_tw"].get(1)
        or buckets["en"].get(16)
        or buckets["en"].get(1)
    )
    style = (
        buckets["en"].get(17)
        or buckets["en"].get(2)
        or buckets["zh_cn"].get(17)
        or buckets["zh_cn"].get(2)
    )
    return zh_name, en_name, family, style


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ranges.sort()
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 1:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _parse_cmap_format12(data: bytes, offset: int) -> list[tuple[int, int]]:
    if offset + 16 > len(data):
        return []
    _, _, _, _, num_groups = struct.unpack_from(">HHIII", data, offset)
    pos = offset + 16
    max_groups = min(num_groups, (len(data) - pos) // 12)
    ranges: list[tuple[int, int]] = []
    for idx in range(max_groups):
        start_c, end_c, start_gid = struct.unpack_from(">III", data, pos + idx * 12)
        if start_gid == 0:
            start_c += 1
        if start_c <= end_c:
            ranges.append((start_c, end_c))
    return _merge_ranges(ranges)


def _parse_cmap_format4(data: bytes, offset: int) -> list[tuple[int, int]]:
    if offset + 14 > len(data):
        return []
    _, _, _, seg_count_x2 = struct.unpack_from(">HHHH", data, offset)
    seg_count = seg_count_x2 // 2
    if seg_count == 0:
        return []

    end_pos = offset + 14
    start_pos = end_pos + seg_count * 2 + 2
    delta_pos = start_pos + seg_count * 2
    range_pos = delta_pos + seg_count * 2
    if range_pos + seg_count * 2 > len(data):
        return []

    end_codes = struct.unpack_from(f">{seg_count}H", data, end_pos)
    start_codes = struct.unpack_from(f">{seg_count}H", data, start_pos)
    id_deltas = struct.unpack_from(f">{seg_count}h", data, delta_pos)
    id_range_offsets = struct.unpack_from(f">{seg_count}H", data, range_pos)

    ranges: list[tuple[int, int]] = []
    for idx in range(seg_count):
        start_c = start_codes[idx]
        end_c = end_codes[idx]
        if start_c > end_c or start_c == 0xFFFF:
            continue
        if end_c == 0xFFFF:
            end_c = 0xFFFE
        delta = id_deltas[idx]
        ro = id_range_offsets[idx]
        if ro == 0:
            zero_c = (-delta) & 0xFFFF
            if start_c <= zero_c <= end_c:
                if start_c < zero_c:
                    ranges.append((start_c, zero_c - 1))
                if zero_c < end_c:
                    ranges.append((zero_c + 1, end_c))
            else:
                ranges.append((start_c, end_c))
        else:
            base = range_pos + idx * 2 + ro
            run_start: int | None = None
            for codepoint in range(start_c, end_c + 1):
                addr = base + (codepoint - start_c) * 2
                if addr + 2 > len(data):
                    break
                gid = struct.unpack_from(">H", data, addr)[0]
                mapped = (gid + delta) & 0xFFFF if gid != 0 else 0
                if mapped != 0:
                    if run_start is None:
                        run_start = codepoint
                elif run_start is not None:
                    ranges.append((run_start, codepoint - 1))
                    run_start = None
            if run_start is not None:
                ranges.append((run_start, end_c))
    return _merge_ranges(ranges)


def _parse_cmap_table(data: bytes) -> list[tuple[int, int]]:
    if len(data) < 4:
        return []
    _, num_subtables = struct.unpack_from(">HH", data, 0)
    max_subtables = min(num_subtables, (len(data) - 4) // 8)
    candidates: list[tuple[int, int, int]] = []
    for idx in range(max_subtables):
        platform_id, encoding_id, sub_offset = struct.unpack_from(">HHI", data, 4 + idx * 8)
        if sub_offset + 2 > len(data):
            continue
        fmt = struct.unpack_from(">H", data, sub_offset)[0]
        if fmt not in (4, 12):
            continue
        if (platform_id, encoding_id) in ((3, 10), (0, 4), (0, 6)) and fmt == 12:
            priority = 0
        elif (platform_id, encoding_id) in ((3, 1), (0, 3), (0, 1), (0, 0)):
            priority = 1 if fmt == 12 else 2
        elif platform_id in (0, 3):
            priority = 3
        else:
            continue
        candidates.append((priority, fmt, sub_offset))

    candidates.sort(key=lambda item: item[0])
    for _, fmt, sub_offset in candidates:
        ranges = (
            _parse_cmap_format12(data, sub_offset)
            if fmt == 12
            else _parse_cmap_format4(data, sub_offset)
        )
        if ranges:
            return ranges
    return []


def read_font_metadata(font_path: Path) -> FontMetadata:
    """只读取 sfnt 表目录及 name/cmap 表，避免将大体积中文字体整文件载入内存。"""
    try:
        with font_path.open("rb") as fp:
            header = fp.read(16)
            if len(header) < 12:
                return FontMetadata()
            tag = header[:4]
            if tag == b"ttcf":
                if len(header) < 16:
                    return FontMetadata()
                num_fonts = struct.unpack_from(">I", header, 8)[0]
                if num_fonts == 0:
                    return FontMetadata()
                font_offset = struct.unpack_from(">I", header, 12)[0]
            elif tag in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1"):
                font_offset = 0
            else:
                return FontMetadata()

            fp.seek(font_offset)
            offset_table = fp.read(12)
            if len(offset_table) < 12:
                return FontMetadata()
            _, num_tables = struct.unpack_from(">4sH", offset_table, 0)
            dir_bytes = fp.read(num_tables * 16)
            if len(dir_bytes) < num_tables * 16:
                return FontMetadata()

            tables: dict[bytes, tuple[int, int]] = {}
            for idx in range(num_tables):
                tbl_tag, _, tbl_off, tbl_len = struct.unpack_from(">4sIII", dir_bytes, idx * 16)
                if tbl_tag in (b"name", b"cmap"):
                    tables[tbl_tag] = (tbl_off, tbl_len)

            zh_name = en_name = family = style = None
            if b"name" in tables:
                off, length = tables[b"name"]
                if 0 < length <= 8 * 1024 * 1024:
                    fp.seek(off)
                    zh_name, en_name, family, style = _parse_name_table(fp.read(length))

            cmap_ranges: list[tuple[int, int]] = []
            if b"cmap" in tables:
                off, length = tables[b"cmap"]
                if 0 < length <= 16 * 1024 * 1024:
                    fp.seek(off)
                    cmap_ranges = _parse_cmap_table(fp.read(length))

            return FontMetadata(
                zh_name=zh_name,
                en_name=en_name,
                family=family,
                style=style,
                cmap_ranges=cmap_ranges,
            )
    except (OSError, struct.error, ValueError):
        return FontMetadata()


def resolve_title_text(
    font_path: Path,
    meta: FontMetadata,
    pil_font: ImageFont.FreeTypeFont,
    source_mode: str,
) -> str:
    stem = font_path.stem
    if source_mode == "filename":
        return stem

    pil_fallback = None
    try:
        pil_family, pil_style = pil_font.getname()
        if pil_family and pil_family.lower() not in PLACEHOLDER_NAMES:
            if pil_style and pil_style.lower() not in REGULAR_STYLES and not pil_family.lower().endswith(pil_style.lower()):
                pil_fallback = f"{pil_family} {pil_style}"
            else:
                pil_fallback = pil_family
    except Exception:
        pass

    if source_mode == "font_name":
        return meta.en_name or pil_fallback or meta.zh_name or stem
    # "auto": 优先内部中文名 → 内部英文名 → Pillow 读取名 → 文件名
    return meta.zh_name or meta.en_name or pil_fallback or stem


# =============================================================================
# 文本过滤、换行与精确排版测量
# =============================================================================

def filter_sample_text(text: str, meta: FontMetadata, skip_unsupported: bool) -> str:
    if not skip_unsupported or not meta.cmap_ranges:
        return text

    raw_lines = text.splitlines()
    kept: list[str] = []
    for line in raw_lines:
        if not line.strip():
            kept.append("")
            continue
        script_chars = [
            ch for ch in line
            if not ch.isspace() and unicodedata.category(ch)[0] in ("L", "N")
        ]
        probe = script_chars if script_chars else [ch for ch in line if not ch.isspace()]
        if not probe:
            kept.append(line)
            continue
        hits = sum(1 for ch in probe if meta.has_codepoint(ord(ch)))
        if (hits / len(probe)) >= 0.4:
            kept.append(line)

    # 整理首尾与连续空行
    cleaned: list[str] = []
    for line in kept:
        if not line:
            if cleaned and cleaned[-1] != "":
                cleaned.append("")
        else:
            cleaned.append(line)
    while cleaned and cleaned[-1] == "":
        cleaned.pop()

    return "\n".join(cleaned) if cleaned else text


def measure_width(font: ImageFont.ImageFont, text: str) -> float:
    if not text:
        return 0.0
    bbox = font.getbbox(text)
    bbox_w = float(bbox[2] - min(0, bbox[0])) if bbox else 0.0
    try:
        advance = float(font.getlength(text))
    except AttributeError:
        advance = bbox_w
    return max(advance, bbox_w)


def tokenize_paragraph(paragraph: str) -> list[str]:
    """切分英文单词与中文单字，并应用基础避头尾标点规则。"""
    raw_tokens = TOKEN_RE.findall(paragraph)
    if not raw_tokens:
        return []

    # 避头标点黏附到前一个非空白 token
    glued_start: list[str] = []
    for token in raw_tokens:
        if (
            len(token) == 1
            and token in NO_START_CHARS
            and glued_start
            and not glued_start[-1].isspace()
        ):
            glued_start[-1] += token
        else:
            glued_start.append(token)

    # 避尾标点黏附到后一个非空白 token
    tokens: list[str] = []
    idx = 0
    while idx < len(glued_start):
        token = glued_start[idx]
        if (
            len(token) == 1
            and token in NO_END_CHARS
            and idx + 1 < len(glued_start)
            and not glued_start[idx + 1].isspace()
        ):
            tokens.append(token + glued_start[idx + 1])
            idx += 2
        else:
            tokens.append(token)
            idx += 1
    return tokens


def break_long_token(token: str, font: ImageFont.ImageFont, max_width: float) -> list[str]:
    pieces: list[str] = []
    current = ""
    for ch in token:
        candidate = current + ch
        if current and measure_width(font, candidate) > max_width:
            pieces.append(current)
            current = ch
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def wrap_paragraph(paragraph: str, font: ImageFont.ImageFont, max_width: float) -> list[str]:
    if not paragraph.strip():
        return []
    if measure_width(font, paragraph) <= max_width:
        return [paragraph]

    tokens = tokenize_paragraph(paragraph)
    lines: list[str] = []
    current = ""

    for token in tokens:
        if not current:
            if token.isspace() and lines:
                continue
            if measure_width(font, token) <= max_width:
                current = token
            else:
                parts = break_long_token(token, font, max_width)
                lines.extend(parts[:-1])
                current = parts[-1]
            continue

        candidate = current + token
        if measure_width(font, candidate.rstrip()) <= max_width:
            current = candidate
        else:
            stripped = current.rstrip()
            if stripped:
                lines.append(stripped)
            if token.isspace():
                current = ""
            elif measure_width(font, token) <= max_width:
                current = token
            else:
                parts = break_long_token(token, font, max_width)
                lines.extend(parts[:-1])
                current = parts[-1]

    final_line = current.rstrip()
    if final_line:
        lines.append(final_line)
    return lines


def truncate_to_width(text: str, font: ImageFont.ImageFont, max_width: float, ellipsis: str = "…") -> str:
    if measure_width(font, text) <= max_width:
        return text
    if measure_width(font, ellipsis) >= max_width:
        return ellipsis
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure_width(font, text[:mid].rstrip() + ellipsis) <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + ellipsis


def measure_sample_block(
    font_path: Path,
    font_size: int,
    text: str,
    max_width: float,
    line_spacing: float,
    paragraph_spacing: float,
) -> MeasuredBlock:
    font = ImageFont.truetype(str(font_path), size=font_size)
    line_step = max(font_size + 2, round(font_size * line_spacing))
    para_gap = max(4, round(font_size * paragraph_spacing))

    placed: list[tuple[int, str]] = []
    rel_y = 0
    min_top: int | None = None
    max_bottom: int | None = None
    left_overhang = 0

    for raw_line in text.splitlines():
        if not raw_line.strip():
            if placed:
                rel_y += para_gap
            continue
        for wrapped in wrap_paragraph(raw_line, font, max_width):
            bbox = font.getbbox(wrapped)
            if bbox:
                l_box, t_box, _, b_box = bbox
                left_overhang = min(left_overhang, l_box)
                top_y = rel_y + t_box
                bot_y = rel_y + b_box
            else:
                top_y = rel_y
                bot_y = rel_y + font_size
            min_top = top_y if min_top is None else min(min_top, top_y)
            max_bottom = bot_y if max_bottom is None else max(max_bottom, bot_y)
            placed.append((rel_y, wrapped))
            rel_y += line_step

    return MeasuredBlock(
        font=font,
        font_size=font_size,
        lines=placed,
        min_top=min_top or 0,
        max_bottom=max_bottom or 0,
        left_overhang=left_overhang,
    )


def clip_block_to_height(
    block: MeasuredBlock,
    max_height: float,
    max_width: float,
    ellipsis: str = "…",
) -> MeasuredBlock:
    if not block.lines or block.total_height <= max_height:
        return block

    kept: list[tuple[int, str]] = []
    min_top: int | None = None
    max_bottom = 0
    left_overhang = 0

    for rel_y, line in block.lines:
        bbox = block.font.getbbox(line)
        t_box = bbox[1] if bbox else 0
        b_box = bbox[3] if bbox else block.font_size
        l_box = bbox[0] if bbox else 0
        cand_min = rel_y + t_box if min_top is None else min(min_top, rel_y + t_box)
        cand_max = max(max_bottom, rel_y + b_box)
        if kept and (cand_max - cand_min) > max_height:
            break
        kept.append((rel_y, line))
        min_top = cand_min
        max_bottom = cand_max
        left_overhang = min(left_overhang, l_box)

    if kept and len(kept) < len(block.lines):
        last_y, last_text = kept[-1]
        trimmed = last_text.rstrip()
        if measure_width(block.font, trimmed + ellipsis) <= max_width:
            ellipsis_text = trimmed + ellipsis
        else:
            ellipsis_text = truncate_to_width(trimmed, block.font, max_width, ellipsis=ellipsis)
        kept[-1] = (last_y, ellipsis_text)

    return MeasuredBlock(
        font=block.font,
        font_size=block.font_size,
        lines=kept,
        min_top=min_top or 0,
        max_bottom=max_bottom,
        left_overhang=left_overhang,
        truncated=len(kept) < len(block.lines),
    )


def fit_title_font(
    title_text: str,
    font_path: Path,
    use_target_font: bool,
    meta: FontMetadata,
    desired_size: int,
    max_width: float,
    ui_font_path: str | None,
) -> tuple[ImageFont.ImageFont, str]:
    can_use_target = use_target_font and meta.supports_text(title_text, min_ratio=0.95)
    min_size = max(18, min(26, desired_size))

    def loader(size: int) -> ImageFont.ImageFont:
        if can_use_target:
            return ImageFont.truetype(str(font_path), size=size)
        ui_font, _ = load_ui_font(size, ui_font_path)
        return ui_font

    ellipsis = "…" if (not can_use_target or meta.has_codepoint(0x2026)) else "..."
    font = loader(desired_size)
    if measure_width(font, title_text) <= max_width:
        return font, title_text

    # 二分搜索不超过最大宽度的最大字号
    lo, hi = min_size, desired_size
    best_font = loader(min_size)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = loader(mid)
        if measure_width(cand, title_text) <= max_width:
            best_font = cand
            lo = mid + 1
        else:
            hi = mid - 1

    final_text = truncate_to_width(title_text, best_font, max_width, ellipsis=ellipsis)
    return best_font, final_text


# =============================================================================
# 预览图绘制
# =============================================================================

def render_font_preview(font_path: Path, config: RenderConfig) -> Image.Image:
    palette = config.palette
    meta = read_font_metadata(font_path)
    probe_font = ImageFont.truetype(str(font_path), size=max(16, config.title_font_size))
    title_text = resolve_title_text(font_path, meta, probe_font, config.title_source)
    cjk_supported = meta.supports_cjk()
    effective_sample = filter_sample_text(config.sample_text, meta, config.skip_unsupported_lines)

    width = config.width
    ui_scale = max(0.6, min(1.5, width / 1600.0))

    if palette.show_card:
        card_margin_x = max(18, round(width * 0.035))
        ref_h = config.height if config.height > 0 else round(width * 0.625)
        card_margin_y = max(18, round(min(width * 0.032, ref_h * 0.048)))
        card_radius = max(12, round(24 * ui_scale))
        pad_x = max(28, round((width - 2 * card_margin_x) * 0.055))
        pad_top = max(28, round(58 * ui_scale))
        pad_bottom = max(28, round(54 * ui_scale))
    else:
        card_margin_x = 0
        card_margin_y = 0
        card_radius = 0
        pad_x = max(32, round(width * 0.065))
        pad_top = max(32, round(66 * ui_scale))
        pad_bottom = max(32, round(62 * ui_scale))

    content_left = card_margin_x + pad_x
    content_right = width - card_margin_x - pad_x
    content_width = max(120, content_right - content_left)

    # --- 计算右上角标签（TTF / OTF，必要时附「仅西文」/「LATIN」）---
    badge_font, ui_has_cjk = load_ui_font(max(12, round(16 * ui_scale)), config.ui_font_path)
    badge_specs: list[tuple[str, int, int, tuple[int, int, int, int]]] = []
    badges_total_w = 0
    badge_gap_x = max(8, round(10 * ui_scale))

    if config.show_metadata:
        labels = [font_path.suffix.lstrip(".").upper() or "FONT"]
        if cjk_supported is False:
            labels.append("仅西文" if ui_has_cjk else "LATIN")
        badge_pad_x = max(10, round(15 * ui_scale))
        badge_pad_y = max(5, round(7 * ui_scale))
        for label in labels:
            bb = badge_font.getbbox(label) or (0, 0, 24, 14)
            tw = bb[2] - bb[0]
            th = bb[3] - bb[1]
            pw = tw + badge_pad_x * 2
            ph = max(th + badge_pad_y * 2, round(30 * ui_scale))
            badge_specs.append((label, pw, ph, bb))
        if badge_specs:
            badges_total_w = sum(item[1] for item in badge_specs) + badge_gap_x * (len(badge_specs) - 1)

    # --- 标题布局（极窄画布下自动隐藏右上标签，避免与标题重叠）---
    title_badge_gap = max(16, round(28 * ui_scale))
    if badge_specs and (content_width - badges_total_w - title_badge_gap) < max(120, content_width * 0.45):
        badge_specs = []
        badges_total_w = 0

    title_max_w = (
        content_width - badges_total_w - title_badge_gap
        if badge_specs
        else content_width
    )
    title_font, fitted_title = fit_title_font(
        title_text=title_text,
        font_path=font_path,
        use_target_font=config.title_use_target_font,
        meta=meta,
        desired_size=config.title_font_size,
        max_width=title_max_w,
        ui_font_path=config.ui_font_path,
    )
    title_bbox = title_font.getbbox(fitted_title) or (0, 0, 100, config.title_font_size)
    title_visual_h = max(1, title_bbox[3] - title_bbox[1])
    title_top = card_margin_y + pad_top
    max_badge_h = max((item[2] for item in badge_specs), default=0)
    header_bottom = title_top + max(title_visual_h, max_badge_h)

    # --- 副标题元信息行高度预留（文本在正文确定字号后生成）---
    meta_font, _ = load_ui_font(max(13, round(18 * ui_scale)), config.ui_font_path)
    meta_top = 0
    if config.show_metadata:
        probe_meta = "Ag正文123" if ui_has_cjk else "Ag123"
        sample_meta_bb = meta_font.getbbox(probe_meta) or (0, 0, 80, 18)
        meta_line_h = max(1, sample_meta_bb[3] - sample_meta_bb[1])
        meta_gap = max(10, round(14 * ui_scale))
        meta_top = header_bottom + meta_gap
        header_bottom = meta_top + meta_line_h

    # --- 分隔横线布局 ---
    gap_above_divider = max(18, round(28 * ui_scale))
    gap_below_divider = max(24, round(40 * ui_scale))
    divider_y = header_bottom + gap_above_divider
    body_top = divider_y + gap_below_divider

    # --- 样例文本测量与高度自适应 ---
    sample_ellipsis = "…" if meta.has_codepoint(0x2026) else "..."
    block = measure_sample_block(
        font_path=font_path,
        font_size=config.sample_font_size,
        text=effective_sample,
        max_width=content_width,
        line_spacing=config.line_spacing,
        paragraph_spacing=config.paragraph_spacing,
    )
    auto_shrunk = False

    if config.height <= 0:
        final_height = body_top + block.total_height + pad_bottom + card_margin_y
    else:
        final_height = config.height
        available_body_h = final_height - card_margin_y - pad_bottom - body_top
        if available_body_h < 60:
            final_height = body_top + block.total_height + pad_bottom + card_margin_y
        elif block.total_height > available_body_h:
            if config.overflow_mode == "expand":
                final_height = body_top + block.total_height + pad_bottom + card_margin_y
            elif config.overflow_mode == "clip":
                block = clip_block_to_height(block, available_body_h, content_width, ellipsis=sample_ellipsis)
            else:
                # "shrink"：二分寻找能完整装进画布的最大字号
                min_sz = min(config.min_sample_font_size, config.sample_font_size)
                lo, hi = min_sz, config.sample_font_size - 1
                best_block: MeasuredBlock | None = None
                while lo <= hi:
                    mid = (lo + hi) // 2
                    cand = measure_sample_block(
                        font_path=font_path,
                        font_size=mid,
                        text=effective_sample,
                        max_width=content_width,
                        line_spacing=config.line_spacing,
                        paragraph_spacing=config.paragraph_spacing,
                    )
                    if cand.total_height <= available_body_h:
                        best_block = cand
                        lo = mid + 1
                    else:
                        hi = mid - 1
                if best_block is not None:
                    block = best_block
                    auto_shrunk = True
                else:
                    min_block = measure_sample_block(
                        font_path=font_path,
                        font_size=min_sz,
                        text=effective_sample,
                        max_width=content_width,
                        line_spacing=config.line_spacing,
                        paragraph_spacing=config.paragraph_spacing,
                    )
                    block = clip_block_to_height(min_block, available_body_h, content_width, ellipsis=sample_ellipsis)
                    auto_shrunk = min_sz < config.sample_font_size

    extra_body_space = max(0, (final_height - card_margin_y - pad_bottom) - (body_top + block.total_height))
    body_start_y = body_top + min(int(extra_body_space * 0.2), round(40 * ui_scale))

    # --- 构造副标题文字（仅在 UI 字体支持中文时输出中文标签，避免系统缺中文字体时出现豆腐块）---
    meta_line_text = ""
    if config.show_metadata:
        parts: list[str] = []
        if ui_has_cjk or font_path.name.isascii():
            parts.append(font_path.name)
        if meta.en_name and meta.en_name.lower() != fitted_title.lower() and meta.en_name.lower() != font_path.stem.lower():
            if ui_has_cjk or meta.en_name.isascii():
                parts.append(meta.en_name)
        elif meta.style and meta.style.lower() not in fitted_title.lower():
            if ui_has_cjk or meta.style.isascii():
                parts.append(meta.style)
        if ui_has_cjk:
            size_note = f"正文 {block.font_size}px" + ("（自动适配）" if auto_shrunk else "")
        else:
            size_note = f"{block.font_size}px" + (" (auto-fit)" if auto_shrunk else "")
        parts.append(size_note)
        sep = "  ·  " if ui_has_cjk else "  |  "
        meta_ellipsis = "…" if ui_has_cjk else "..."
        meta_line_text = truncate_to_width(sep.join(parts), meta_font, content_width, ellipsis=meta_ellipsis)

    # =========================================================================
    # 渲染阶段：先用 2x 超采样画卡片、标签和分隔线，再转为 RGB 绘制锐利文字
    # =========================================================================
    canvas = Image.new("RGBA", (width, final_height), (*palette.bg, 255))

    if palette.show_card and palette.shadow_alpha > 0:
        shadow_layer = Image.new("RGBA", (width, final_height), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow_layer)
        shadow_offset = max(4, round(10 * ui_scale))
        shadow_blur = max(8, round(20 * ui_scale))
        sdraw.rounded_rectangle(
            (
                card_margin_x,
                card_margin_y + shadow_offset,
                width - card_margin_x,
                final_height - card_margin_y + shadow_offset,
            ),
            radius=card_radius,
            fill=(*palette.shadow, palette.shadow_alpha),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=shadow_blur))
        canvas = Image.alpha_composite(canvas, shadow_layer)

    # 2x 超采样绘制圆角卡片、标签胶囊、分隔线
    scale = 2
    vector_layer = Image.new("RGBA", (width * scale, final_height * scale), (0, 0, 0, 0))
    vdraw = ImageDraw.Draw(vector_layer)

    if palette.show_card:
        vdraw.rounded_rectangle(
            (
                card_margin_x * scale,
                card_margin_y * scale,
                (width - card_margin_x) * scale,
                (final_height - card_margin_y) * scale,
            ),
            radius=card_radius * scale,
            fill=(*palette.card, 255),
            outline=(*palette.border, 255),
            width=scale,
        )

    # 计算并绘制右上角标签底框
    badge_positions: list[tuple[str, float, float, int, int, tuple[int, int, int, int]]] = []
    if badge_specs:
        cursor_x = content_right
        for label, pw, ph, bb in reversed(badge_specs):
            bx0 = cursor_x - pw
            by0 = title_top + max(0.0, (title_visual_h - ph) / 2.0)
            vdraw.rounded_rectangle(
                (bx0 * scale, by0 * scale, (bx0 + pw) * scale, (by0 + ph) * scale),
                radius=(ph / 2.0) * scale,
                fill=(*palette.badge_bg, 255),
                outline=(*palette.badge_border, 255),
                width=scale,
            )
            badge_positions.append((label, bx0, by0, pw, ph, bb))
            cursor_x = bx0 - badge_gap_x

    # 绘制分隔横线
    div_y_s = divider_y * scale
    if config.divider_style == "dashed":
        dash_len = max(8, round(14 * ui_scale)) * scale
        dash_gap = max(6, round(10 * ui_scale)) * scale
        x = content_left * scale
        x_end = content_right * scale
        line_h = max(2, round(1.5 * scale))
        while x < x_end:
            seg_end = min(x + dash_len, x_end)
            vdraw.rectangle((x, div_y_s - line_h // 2, seg_end, div_y_s + (line_h - line_h // 2)), fill=(*palette.divider, 255))
            x += dash_len + dash_gap
    elif config.divider_style == "solid":
        line_h = max(2, round(2 * ui_scale * scale))
        vdraw.rectangle(
            (content_left * scale, div_y_s - line_h // 2, content_right * scale, div_y_s + (line_h - line_h // 2)),
            fill=(*palette.divider, 255),
        )
    else:
        # "accent"：全宽 1px 细线 + 左侧圆角主题色短条
        hair_h = max(2, round(1.2 * scale))
        vdraw.rectangle(
            (content_left * scale, div_y_s - hair_h // 2, content_right * scale, div_y_s + (hair_h - hair_h // 2)),
            fill=(*palette.divider, 255),
        )
        accent_w = min(content_width, max(44, round(68 * ui_scale))) * scale
        accent_h = max(4, round(3.5 * ui_scale * scale))
        vdraw.rounded_rectangle(
            (
                content_left * scale,
                div_y_s - accent_h // 2,
                content_left * scale + accent_w,
                div_y_s + (accent_h - accent_h // 2),
            ),
            radius=accent_h // 2,
            fill=(*palette.accent, 255),
        )

    vector_layer = vector_layer.resize((width, final_height), LANCZOS)
    canvas = Image.alpha_composite(canvas, vector_layer)

    # 转为纯 RGB 再绘制文字，确保 FreeType 灰度抗锯齿效果最佳
    image = canvas.convert("RGB")
    draw = ImageDraw.Draw(image)

    # 1. 字体名称
    draw.text(
        (content_left - title_bbox[0], title_top - title_bbox[1]),
        fitted_title,
        font=title_font,
        fill=palette.title,
    )

    # 2. 标签文字（视觉居中）
    for label, bx0, by0, pw, ph, bb in badge_positions:
        tw = bb[2] - bb[0]
        th = bb[3] - bb[1]
        tx = bx0 + (pw - tw) / 2.0 - bb[0]
        ty = by0 + (ph - th) / 2.0 - bb[1]
        draw.text((tx, ty), label, font=badge_font, fill=palette.badge_text)

    # 3. 副标题辅助信息
    if meta_line_text:
        mbb = meta_font.getbbox(meta_line_text) or (0, 0, 0, 0)
        draw.text(
            (content_left - mbb[0], meta_top - mbb[1]),
            meta_line_text,
            font=meta_font,
            fill=palette.muted,
        )

    # 4. 样例文本
    draw_x = content_left - block.left_overhang
    for rel_y, line in block.lines:
        draw_y = body_start_y + rel_y - block.min_top
        draw.text((draw_x, draw_y), line, font=block.font, fill=palette.text)

    return image


# =============================================================================
# 文件扫描、输出规划与原子保存
# =============================================================================

def collect_fonts(input_root: Path, output_root: Path, recursive: bool) -> list[Path]:
    extensions = {"." + ext.lower().lstrip(".") for ext in FONT_EXTENSIONS}
    fonts: list[Path] = []
    resolved_output = output_root.resolve()

    if not recursive:
        for item in sorted(input_root.iterdir(), key=lambda p: p.name.lower()):
            if item.is_file() and not item.is_symlink() and item.suffix.lower() in extensions:
                fonts.append(item)
        return fonts

    def walk_error(error: OSError) -> None:
        raise error

    for directory, dirs, files in os.walk(input_root, onerror=walk_error):
        current = Path(directory)
        dirs[:] = sorted(
            (
                name
                for name in dirs
                if not (current / name).is_symlink()
                and (current / name).resolve() != resolved_output
            ),
            key=str.lower,
        )
        for name in sorted(files, key=str.lower):
            path = current / name
            if path.suffix.lower() in extensions and not path.is_symlink() and path.is_file():
                fonts.append(path)
    return fonts


def plan_outputs(
    sources: list[Path],
    input_root: Path,
    output_root: Path,
    suffix: str,
) -> list[tuple[Path, Path]]:
    # 先检测同目录下是否存在同名不同后缀的字体（如 Foo.ttf 与 Foo.otf）
    stem_counts: dict[Path, int] = {}
    for src in sources:
        rel_stem = src.relative_to(input_root).with_suffix("")
        stem_counts[rel_stem] = stem_counts.get(rel_stem, 0) + 1

    jobs: list[tuple[Path, Path]] = []
    for src in sources:
        rel = src.relative_to(input_root)
        rel_stem = rel.with_suffix("")
        if stem_counts[rel_stem] > 1:
            ext_tag = src.suffix.lstrip(".").lower()
            out_rel = rel.with_name(f"{rel.stem}_{ext_tag}{suffix}")
        else:
            out_rel = rel.with_suffix(suffix)
        jobs.append((src, output_root / out_rel))
    return jobs


def save_image_atomic(image: Image.Image, destination: Path, pil_format: str, quality: int) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_kwargs: dict[str, object] = {}
    if pil_format == "PNG":
        save_kwargs["optimize"] = True
    elif pil_format == "JPEG":
        save_kwargs.update(quality=quality, subsampling=0, optimize=True)
    elif pil_format == "WEBP":
        save_kwargs.update(quality=quality, method=6)

    fd, tmp_name = tempfile.mkstemp(prefix=".preview_", suffix=destination.suffix, dir=destination.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        image.save(tmp_path, format=pil_format, **save_kwargs)
        os.replace(tmp_path, destination)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


# =============================================================================
# 命令行入口
# =============================================================================

def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="批量为 TTF/OTF 字体生成预览图片（默认参数可在脚本顶部配置区修改）。"
    )
    parser.add_argument("input_dir", nargs="?", default=None, help=f"输入字体目录（默认：{INPUT_DIR}）")
    parser.add_argument("output_dir", nargs="?", default=None, help="输出图片目录（默认：输入目录/previews）")
    parser.add_argument("--theme", choices=sorted(THEMES), default=THEME, help=f"配色主题（默认：{THEME}）")
    parser.add_argument("--width", type=int, default=IMAGE_WIDTH, help=f"图片宽度，像素（默认：{IMAGE_WIDTH}）")
    parser.add_argument("--height", type=int, default=IMAGE_HEIGHT, help=f"图片高度，0 表示自适应（默认：{IMAGE_HEIGHT}）")
    parser.add_argument("--title-size", type=int, default=TITLE_FONT_SIZE, help=f"字体名称字号（默认：{TITLE_FONT_SIZE}）")
    parser.add_argument("--sample-size", type=int, default=SAMPLE_FONT_SIZE, help=f"样例文本字号（默认：{SAMPLE_FONT_SIZE}）")
    parser.add_argument("--format", choices=["png", "webp", "jpg", "jpeg"], default=OUTPUT_FORMAT.lower(), help=f"输出格式（默认：{OUTPUT_FORMAT}）")
    parser.add_argument("--text", default=None, help="临时覆盖样例文本（支持 \\n 换行）")
    parser.add_argument("--no-recursive", action="store_true", help="不递归扫描子目录")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)

    if args.input_dir is not None:
        input_root = Path(args.input_dir).expanduser()
    else:
        input_root = resolve_config_path(INPUT_DIR)
    if not input_root.exists() or not input_root.is_dir():
        print(f"错误：输入目录不存在或不是文件夹：{input_root}", file=sys.stderr)
        return 1

    if args.output_dir is not None:
        output_root = Path(args.output_dir).expanduser()
    elif OUTPUT_DIR:
        output_root = resolve_config_path(OUTPUT_DIR)
    else:
        output_root = input_root / "previews"

    if args.width < 240:
        print("错误：图片宽度不能小于 240 像素。", file=sys.stderr)
        return 1
    if args.height < 0:
        print("错误：图片高度不能为负数（设为 0 可自动适应内容高度）。", file=sys.stderr)
        return 1
    if args.title_size <= 0 or args.sample_size <= 0:
        print("错误：字号必须为正整数。", file=sys.stderr)
        return 1

    fmt_key = args.format.lower()
    if fmt_key not in FORMAT_INFO:
        print(f"错误：不支持的输出格式 {args.format!r}，可选：png / webp / jpg", file=sys.stderr)
        return 1
    pil_format, out_suffix = FORMAT_INFO[fmt_key]

    try:
        palette = build_palette(args.theme)
    except ValueError as err:
        print(f"错误：{err}", file=sys.stderr)
        return 1

    sample_text = args.text.replace("\\n", "\n") if args.text is not None else SAMPLE_TEXT
    recursive = RECURSIVE and not args.no_recursive

    config = RenderConfig(
        width=args.width,
        height=args.height,
        output_format=pil_format,
        image_quality=IMAGE_QUALITY,
        title_source=TITLE_SOURCE,
        title_use_target_font=TITLE_USE_TARGET_FONT,
        title_font_size=args.title_size,
        sample_font_size=args.sample_size,
        min_sample_font_size=MIN_SAMPLE_FONT_SIZE,
        line_spacing=LINE_SPACING,
        paragraph_spacing=PARAGRAPH_SPACING,
        overflow_mode=OVERFLOW_MODE,
        skip_unsupported_lines=SKIP_UNSUPPORTED_LINES,
        sample_text=sample_text,
        divider_style=DIVIDER_STYLE,
        show_metadata=SHOW_METADATA,
        palette=palette,
        ui_font_path=UI_FONT_PATH,
    )

    fonts = collect_fonts(input_root, output_root, recursive=recursive)
    if not fonts:
        exts = ", ".join(sorted(FONT_EXTENSIONS))
        print(f"未在 {input_root} 中找到字体文件（后缀：{exts}）。")
        return 0

    jobs = plan_outputs(fonts, input_root, output_root, out_suffix)
    total = len(jobs)
    succeeded = 0
    failed = 0

    print(f"共找到 {total} 个字体，开始生成预览图 → {output_root}")
    for index, (src, dst) in enumerate(jobs, start=1):
        rel_src = src.relative_to(input_root)
        try:
            image = render_font_preview(src, config)
            save_image_atomic(image, dst, pil_format, config.image_quality)
            succeeded += 1
            print(f"[{index}/{total}] 完成：{rel_src} -> {dst.relative_to(output_root)} ({image.width}x{image.height})")
        except Exception as err:
            failed += 1
            print(f"[{index}/{total}] 失败：{rel_src} ({err})", file=sys.stderr)

    print(f"全部处理完成：成功 {succeeded} 个，失败 {failed} 个。输出目录：{output_root}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
