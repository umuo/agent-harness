"""
生成 Q007 的动画二：同一时刻发来的消息，五种策略分别在什么时候被处理。

所属阶段：文档配套工具（问答笔记 Q007，见 DECISIONS D017）
解决的坑：
  - 五种策略（拒绝、排队、插话、打断、回滚）用表格对比很抽象，放在同一条时间轴上一起播放，
    "谁浪费了工作、谁响应最快、谁要等最久"一眼就能看出来。
设计要点：
  - 每一行是一条时间轴，由若干"片段"（模型调用、工具执行……）组成；播放头从左往右走，
    片段只画到播放头为止，看起来就像任务在实时推进。
  - 片段可以带 void_at：播放头到达这个时刻后，这一段变成灰色斜线，表示"作废/被撤销"。
业界参考：
  - LangGraph 部署平台的 double texting 策略：reject / enqueue / interrupt / rollback。
  - Claude Code、Codex CLI 的插话（steer）。
运行方式：
  uv run python tools/animations/q007_strategies.py
"""

from dataclasses import dataclass

from common import (
    ASSETS_DIR,
    GRAY,
    GREEN,
    INK,
    LINE,
    MUTED,
    ORANGE,
    PANEL,
    PURPLE,
    RED,
    WHITE,
    Frame,
    caption_bar,
    dashed_line,
    font,
    save_gif,
)
from PIL import Image, ImageDraw

WIDTH, HEIGHT = 960, 600
AXIS_X0, AXIS_X1 = 206, 940
ROW_TOP, ROW_HEIGHT = 96, 78
BAR_HEIGHT = 28
CAPTION_BOX = (20, 530, 940, 588)
T_END = 24.0
MESSAGE_AT = 6.0
"""用户发来新消息的时刻：正在执行工具 B。"""


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    label: str
    color: str
    void_at: float | None = None
    """播放头到达这个时刻后，这一段变成"作废"。"""
    void_label: str = ""


@dataclass(frozen=True)
class Marker:
    at: float
    label: str
    color: str
    wait_until: float | None = None
    """消息被搁置到什么时刻才处理：在时间轴上方画一条等待箭头。"""


@dataclass(frozen=True)
class Row:
    name: str
    subtitle: str
    segments: tuple[Segment, ...]
    markers: tuple[Marker, ...]
    done_at: float


def _task(offset: float, color_after: float | None = None, *, tag: str = "") -> list[Segment]:
    """一个标准任务：模型 → 工具 A → 工具 B → 模型 → 工具 → 模型给出回答。

    color_after：从这个时刻起的片段改用橙色，表示"已经按新消息在做"。
    """
    plan = [
        (0, 3, "模型", PURPLE),
        (3, 5, "工具 A", GREEN),
        (5, 7, "工具 B", GREEN),
        (7, 10, "模型", PURPLE),
        (10, 12, "工具", GREEN),
        (12, 15, "回答", PURPLE),
    ]
    segments: list[Segment] = []
    for start, end, label, color in plan:
        s, e = start + offset, end + offset
        new = color_after is not None and s >= color_after
        # 第一段"按新消息在做"的片段换成 tag 文字，突出转折点。
        first_new = new and not any(seg.color == ORANGE for seg in segments)
        segments.append(
            Segment(s, e, tag if first_new and tag else label, ORANGE if new else color)
        )
    return segments


def _rows() -> list[Row]:
    base = _task(0)
    reject = Row(
        "拒绝",
        "reject",
        tuple(base),
        (Marker(MESSAGE_AT, "直接拒收（409），消息丢失", RED),),
        done_at=15,
    )
    enqueue = Row(
        "排队",
        "enqueue",
        (*base, Segment(15, 18, "处理新消息", ORANGE)),
        (Marker(MESSAGE_AT, "进队列，一直等到任务结束", ORANGE, wait_until=15),),
        done_at=18,
    )
    steer = Row(
        "插话",
        "steer",
        tuple(_task(0, color_after=7, tag="看到补充")),
        (Marker(MESSAGE_AT, "进收件箱，工具 B 跑完后注入", ORANGE, wait_until=7),),
        done_at=15,
    )
    interrupt = Row(
        "打断",
        "interrupt",
        (
            Segment(0, 3, "模型", PURPLE),
            Segment(3, 5, "工具 A", GREEN),
            Segment(5, MESSAGE_AT, "工具 B", GREEN, void_at=MESSAGE_AT, void_label="取消"),
            *(
                Segment(s.start - 1, s.end - 1, s.label, s.color)
                for s in _task(0, color_after=7, tag="带新消息重来")[3:]
            ),
        ),
        (Marker(MESSAGE_AT, "立即取消，补一条“已中断”结果", RED),),
        done_at=14,
    )
    rollback = Row(
        "回滚",
        "rollback",
        (
            Segment(0, 3, "模型", PURPLE, void_at=MESSAGE_AT, void_label="已撤销"),
            Segment(3, 5, "工具 A", GREEN, void_at=MESSAGE_AT, void_label="已撤销"),
            Segment(5, MESSAGE_AT, "工具 B", GREEN, void_at=MESSAGE_AT, void_label="撤销"),
            *_task(MESSAGE_AT, color_after=MESSAGE_AT, tag="从头重来"),
        ),
        (Marker(MESSAGE_AT, "撤销本次全部进度，从头开始", RED),),
        done_at=21,
    )
    return [reject, enqueue, steer, interrupt, rollback]


# ---------------------------------------------------------------- 绘制


def _x(t: float) -> float:
    return AXIS_X0 + (AXIS_X1 - AXIS_X0) * t / T_END


def _draw_void(image: Image.Image, box: tuple[float, float, float, float]) -> None:
    """灰色斜线块：表示这一段工作被作废了。"""
    x0, y0, x1, y1 = (round(v) for v in box)
    if x1 - x0 < 2:
        return
    patch = Image.new("RGB", (x1 - x0, y1 - y0), "#ECEFF1")
    patch_draw = ImageDraw.Draw(patch)
    for x in range(-(y1 - y0), x1 - x0, 8):
        patch_draw.line([(x, y1 - y0), (x + (y1 - y0), 0)], fill=GRAY, width=2)
    image.paste(patch, (x0, y0))
    ImageDraw.Draw(image).rectangle((x0, y0, x1 - 1, y1 - 1), outline=GRAY, width=1)


def _draw_row(image: Image.Image, row: Row, index: int, t: float) -> None:
    draw = ImageDraw.Draw(image)
    top = ROW_TOP + index * ROW_HEIGHT
    bar_top, bar_bottom = top + 14, top + 14 + BAR_HEIGHT
    draw.rounded_rectangle((20, top, AXIS_X1, top + ROW_HEIGHT - 8), radius=10, fill=PANEL)
    draw.text((36, top + 24), row.name, font=font(20, bold=True), fill=INK, anchor="lm")
    draw.text((36, top + 50), row.subtitle, font=font(14), fill=MUTED, anchor="lm")

    for segment in row.segments:
        visible_end = min(segment.end, t)
        if visible_end <= segment.start:
            continue
        x0, x1 = _x(segment.start) + 1, _x(visible_end) - 1
        voided = segment.void_at is not None and t >= segment.void_at
        if voided:
            _draw_void(image, (x0, bar_top, x1, bar_bottom))
            draw = ImageDraw.Draw(image)
        else:
            draw.rounded_rectangle((x0, bar_top, x1, bar_bottom), radius=6, fill=segment.color)
        label = segment.void_label if voided else segment.label
        label_color = MUTED if voided else WHITE
        if visible_end >= segment.end and draw.textlength(label, font=font(13)) < x1 - x0 - 6:
            center = ((x0 + x1) / 2, (bar_top + bar_bottom) / 2)
            draw.text(center, label, font=font(13), fill=label_color, anchor="mm")

    for marker in row.markers:
        if t < marker.at:
            continue
        x = _x(marker.at)
        draw.polygon(
            [(x - 7, bar_top - 12), (x + 7, bar_top - 12), (x, bar_top - 2)], fill=marker.color
        )
        if marker.wait_until is not None and t > marker.at:
            end_x = _x(min(t, marker.wait_until))
            dashed_line(draw, (x, bar_top - 7), (end_x, bar_top - 7), fill=marker.color, width=2)
        draw.text(
            (x + 6, bar_bottom + 12), marker.label, font=font(13), fill=marker.color, anchor="lm"
        )

    if t >= row.done_at:
        x = _x(row.done_at) + 6
        y = (bar_top + bar_bottom) / 2
        badge_width = draw.textlength("完成", font=font(13, bold=True)) + 14
        draw.rounded_rectangle((x, y - 11, x + badge_width, y + 11), radius=11, fill=GREEN)
        draw.text(
            (x + badge_width / 2, y), "完成", font=font(13, bold=True), fill=WHITE, anchor="mm"
        )


def _caption(t: float) -> str:
    if t < MESSAGE_AT:
        return "Agent 按计划执行任务：模型 → 工具 A → 工具 B → 模型 → ……"
    if t < 7:
        return "t=6：执行工具 B 的时候，用户发来一条新消息。五种策略在同一时刻做出了不同反应。"
    if t < 15:
        return "插话等工具 B 跑完（t=7）注入；打断立刻重来，工具 B 白跑；回滚把已做完的也撤销了。"
    return "排队要等整个任务结束（t=15）才开始处理新消息；拒绝则直接把消息丢掉。"


def render(rows: list[Row], t: float, caption: str) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(image)
    draw.text(
        (WIDTH / 2, 30),
        "同一时刻发来的消息：五种策略分别什么时候处理",
        font=font(22, bold=True),
        fill=INK,
        anchor="mm",
    )
    # 时间刻度
    for tick in range(0, int(T_END) + 1, 2):
        x = _x(tick)
        draw.line([(x, 70), (x, 80)], fill=MUTED, width=1)
        draw.text((x, 62), f"t={tick}", font=font(12), fill=MUTED, anchor="mm")
    draw.line([(AXIS_X0, 80), (AXIS_X1, 80)], fill=LINE, width=2)

    for index, row in enumerate(rows):
        _draw_row(image, row, index, t)

    draw = ImageDraw.Draw(image)
    bottom = ROW_TOP + len(rows) * ROW_HEIGHT - 8
    if t >= MESSAGE_AT:
        x = _x(MESSAGE_AT)
        dashed_line(draw, (x, 84), (x, bottom), fill=RED, width=2, dash=6)
        draw.text((x + 6, 90), "用户发来新消息", font=font(13, bold=True), fill=RED, anchor="lm")
    # 播放头
    x = _x(t)
    draw.line([(x, 80), (x, bottom)], fill=INK, width=2)

    caption_bar(image, caption, CAPTION_BOX)
    return image


def build_frames() -> list[Frame]:
    rows = _rows()
    frames: list[Frame] = []
    pauses = {MESSAGE_AT: 1800, 7.0: 1500, 15.0: 1500}
    steps = int(T_END * 4)
    for i in range(steps + 1):
        t = i / 4
        frames.append(Frame(render(rows, t, _caption(t)), pauses.get(t, 70)))
    summary = "插话：既能及时纠正方向，又不浪费已经完成的工作，代价是实现最复杂。"
    frames.append(Frame(render(rows, T_END, summary), 4000))
    return frames


if __name__ == "__main__":
    save_gif(build_frames(), ASSETS_DIR / "q007" / "strategies.gif")
