"""
文档动画的公共绘图工具：中文字体、配色、基础图形和 GIF 保存。

所属阶段：文档配套工具（见 DECISIONS D017）
解决的坑：
  - Pillow 默认字体不支持中文，直接画中文只会得到方框：
    按顺序查找系统里的中文字体，找不到就明确报错。
  - 每帧单独量化调色板时，GIF 体积会变大；共用调色板时如果漏掉关键帧，
    只在那几帧出现的颜色（比如红色警告框）会被量化成相近色。
设计要点：
  - 只放和具体动画无关的工具函数，每个动画脚本自己描述"场景"和"帧序列"。
业界参考：
  - Pillow 官方文档：ImageDraw 的文本锚点（anchor）与 GIF 多帧保存（save_all / append_images）。
"""

import functools
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# 仓库根目录下的文档资源目录。
ASSETS_DIR = Path(__file__).resolve().parents[2] / "docs" / "assets"

# 按顺序尝试的中文字体（macOS 优先，其次是常见 Linux 发行版里的 Noto CJK）。
_FONT_CANDIDATES = (
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
)

# 配色：和文档里的角色一一对应，所有动画共用，保证风格统一。
WHITE = "#FFFFFF"
INK = "#2D3436"
MUTED = "#636E72"
LINE = "#DFE6E9"
PANEL = "#F7F9FA"
BLUE = "#0984E3"
PURPLE = "#6C5CE7"
GREEN = "#00A884"
ORANGE = "#E67E22"
RED = "#D63031"
GRAY = "#B2BEC3"
DARK = "#2D3436"


@dataclass(frozen=True)
class Frame:
    """一帧画面和它停留的时长。"""

    image: Image.Image
    duration_ms: int


@functools.cache
def _font_path() -> str:
    for candidate in _FONT_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    sys.exit("找不到中文字体，请在 tools/animations/common.py 的 _FONT_CANDIDATES 里补充字体路径。")


@functools.cache
def font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    """按字号取字体。.ttc 字体集合里第 2 个通常是粗体，没有就退回常规体。"""
    path = _font_path()
    if bold:
        try:
            return ImageFont.truetype(path, size, index=1)
        except OSError:
            pass
    return ImageFont.truetype(path, size, index=0)


def tint(color: str, amount: float) -> str:
    """把颜色和白色按比例混合，amount 越小越浅。用来画卡片的浅色底。"""
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    mix = [round(255 - (255 - c) * amount) for c in (r, g, b)]
    return "#{:02X}{:02X}{:02X}".format(*mix)


def ease(t: float) -> float:
    """缓入缓出：让移动的卡片起步和停下时更自然。"""
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def wrap(draw: ImageDraw.ImageDraw, text: str, size: int, max_width: float) -> list[str]:
    """按字符贪心折行（中文没有空格分词，只能逐字判断宽度）。"""
    lines: list[str] = []
    current = ""
    for char in text:
        if draw.textlength(current + char, font=font(size)) > max_width and current:
            lines.append(current)
            current = char
        else:
            current += char
    if current:
        lines.append(current)
    return lines


def dashed_line(
    draw: ImageDraw.ImageDraw,
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    fill: str,
    width: int = 2,
    dash: int = 8,
) -> None:
    """画虚线。Pillow 没有内置虚线，按小段逐段画。"""
    (x0, y0), (x1, y1) = start, end
    length = max(abs(x1 - x0), abs(y1 - y0))
    steps = max(int(length // dash), 1)
    for i in range(0, steps, 2):
        a, b = i / steps, min((i + 1) / steps, 1.0)
        draw.line(
            [(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)],
            fill=fill,
            width=width,
        )


def caption_bar(image: Image.Image, text: str, box: tuple[int, int, int, int]) -> None:
    """底部深色说明条，最多两行。"""
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(box, radius=10, fill=DARK)
    x0, y0, x1, y1 = box
    lines = wrap(draw, text, 18, x1 - x0 - 32)[:2]
    line_height = 26
    top = (y0 + y1) / 2 - line_height * len(lines) / 2 + line_height / 2
    for i, line in enumerate(lines):
        draw.text((x0 + 16, top + i * line_height), line, font=font(18), fill=WHITE, anchor="lm")


def save_gif(frames: list[Frame], path: Path) -> None:
    """把帧序列保存成循环播放的 GIF。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    # 坑：每帧各自生成调色板时，相邻帧的颜色编号对不上，GIF 无法只存"变化的区域"，
    #     每一帧都要完整存一遍，文件会大好几倍。
    #     所以先从代表性画面里统一算出一套调色板，所有帧共用。
    # 坑：如果只按固定步长抽样，停留时间长但只占 1 帧的关键画面（例如错误示范里的红色）
    #     可能刚好被跳过，导致调色板里没有这种颜色、被近似成橙色。
    #     因此把所有停留 >= 400ms 的关键帧也纳入抽样。
    step = max(len(frames) // 8, 1)
    sample_indices = sorted(
        set(range(0, len(frames), step))
        | {i for i, f in enumerate(frames) if f.duration_ms >= 400}
        | {len(frames) - 1}
    )
    samples = [frames[i] for i in sample_indices]
    width, height = frames[0].image.size
    montage = Image.new("RGB", (width, height * len(samples)))
    for i, sample in enumerate(samples):
        montage.paste(sample.image, (0, height * i))
    palette = montage.quantize(colors=128, method=Image.Quantize.MEDIANCUT)
    images = [f.image.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    images[0].save(
        path,
        save_all=True,
        append_images=images[1:],
        duration=[f.duration_ms for f in frames],
        loop=0,
        optimize=True,
    )
    size_kb = path.stat().st_size // 1024
    print(f"已生成 {path.relative_to(ASSETS_DIR.parent.parent)}（{len(frames)} 帧，{size_kb} KB）")
