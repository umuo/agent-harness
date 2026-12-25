"""
生成 Q007 的动画一：插话（steering）——消息怎样在轮次边界被安全地注入对话历史。

所属阶段：文档配套工具（问答笔记 Q007，见 DECISIONS D017）
解决的坑：
  - 静态时序图看不出"消息先等着、到边界才插进去"的时间差，也看不出插错位置为什么会 400。
设计要点：
  - 一帧 = 一个 SteerScene（左边是对话历史，右边是模型、工具、收件箱、用户四个区域，底部是说明）。
  - 帧序列在 build_frames() 里按"讲故事"的顺序写出来，改流程只需要改这里。
业界参考：
  - Claude Code：工作时输入的消息等当前这批工具调用结束后插入同一轮。
  - Codex CLI 的 steer：在下一个步骤把消息插入当前这一轮。
运行方式：
  uv run python tools/animations/q007_steering.py
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace

from common import (
    ASSETS_DIR,
    BLUE,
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
    ease,
    font,
    save_gif,
    tint,
)
from PIL import Image, ImageDraw

WIDTH, HEIGHT = 960, 560
HISTORY_BOX = (20, 64, 480, 476)
CARD_X0, CARD_X1 = 36, 464
CARD_TOP, CARD_HEIGHT, CARD_GAP = 104, 38, 20
MODEL_BOX = (500, 64, 940, 160)
TOOL_BOX = (500, 172, 940, 268)
INBOX_BOX = (500, 280, 940, 376)
USER_BOX = (500, 388, 940, 476)
CAPTION_BOX = (20, 490, 940, 548)
SMALL_CARD_WIDTH = 300
MESSAGE = "改用 Python 3.12！"


@dataclass(frozen=True)
class Card:
    """对话历史里的一条消息。style：normal 正常 / ghost 错误示范 / pending 尚未写入的占位。"""

    role: str
    text: str
    color: str
    style: str = "normal"


@dataclass(frozen=True)
class SteerScene:
    history: tuple[Card, ...]
    caption: str
    model_status: str = "空闲"
    model_progress: float | None = None
    tool_status: str = "空闲"
    tool_progress: float | None = None
    inbox: tuple[str, ...] = ()
    user_text: str = ""
    boundary_after: int | None = None
    """在第几条历史消息下方画"轮次边界"线。"""
    wrong_insert: bool = False
    flying: tuple[Card, float, float] | None = None
    """正在飞行的卡片和它当前的左上角坐标。"""


USER_TASK = Card("用户", "帮我修复失败的测试", BLUE)
CALL = Card("助手", "调用 read_file、run_tests", PURPLE)
RESULT_A = Card("工具结果", "read_file：test_api.py 的内容…", GREEN)
RESULT_B = Card("工具结果", "run_tests：3 个用例失败", GREEN)
INJECTED = Card("用户·中途补充", MESSAGE, ORANGE)
REPLY = Card("助手", "好的，按 Python 3.12 的写法修改…", PURPLE)


# ---------------------------------------------------------------- 绘制


def _card_y(index: int) -> int:
    return CARD_TOP + index * (CARD_HEIGHT + CARD_GAP)


def _draw_card(draw: ImageDraw.ImageDraw, card: Card, x0: float, y0: float, width: float) -> None:
    x1, y1 = x0 + width, y0 + CARD_HEIGHT
    if card.style == "pending":
        draw.rounded_rectangle((x0, y0, x1, y1), radius=8, fill=WHITE, outline=GRAY, width=2)
        draw.text((x0 + 12, y0 + CARD_HEIGHT / 2), card.text, font=font(15), fill=GRAY, anchor="lm")
        return
    outline = RED if card.style == "ghost" else card.color
    draw.rounded_rectangle(
        (x0, y0, x1, y1), radius=8, fill=tint(card.color, 0.12), outline=outline, width=2
    )
    tag_width = draw.textlength(card.role, font=font(14, bold=True)) + 16
    draw.rounded_rectangle((x0 + 6, y0 + 6, x0 + 6 + tag_width, y1 - 6), radius=6, fill=card.color)
    draw.text(
        (x0 + 6 + tag_width / 2, y0 + CARD_HEIGHT / 2),
        card.role,
        font=font(14, bold=True),
        fill=WHITE,
        anchor="mm",
    )
    draw.text(
        (x0 + tag_width + 16, y0 + CARD_HEIGHT / 2), card.text, font=font(15), fill=INK, anchor="lm"
    )


def _draw_panel(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], title: str) -> None:
    draw.rounded_rectangle(box, radius=12, fill=PANEL, outline=LINE, width=2)
    draw.text((box[0] + 14, box[1] + 18), title, font=font(16, bold=True), fill=INK, anchor="lm")


def _draw_status(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    status: str,
    progress: float | None,
    color: str,
) -> None:
    active = status != "空闲"
    draw.text(
        (box[0] + 14, box[1] + 50),
        status,
        font=font(17),
        fill=color if active else MUTED,
        anchor="lm",
    )
    if progress is not None:
        x0, y0, x1, y1 = box[0] + 14, box[3] - 22, box[2] - 14, box[3] - 12
        draw.rounded_rectangle((x0, y0, x1, y1), radius=5, fill=LINE)
        draw.rounded_rectangle((x0, y0, x0 + (x1 - x0) * progress, y1), radius=5, fill=color)


def render(scene: SteerScene) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(image)
    draw.text(
        (WIDTH / 2, 32),
        "插话（steering）：消息在轮次边界注入对话历史",
        font=font(22, bold=True),
        fill=INK,
        anchor="mm",
    )

    _draw_panel(draw, HISTORY_BOX, "对话历史（下一次发给模型的输入）")
    for index, card in enumerate(scene.history):
        _draw_card(draw, card, CARD_X0, _card_y(index), CARD_X1 - CARD_X0)

    if scene.boundary_after is not None:
        y = _card_y(scene.boundary_after) + CARD_HEIGHT + CARD_GAP / 2
        dashed_line(draw, (CARD_X0, y), (CARD_X1 - 78, y), fill=ORANGE, width=3)
        draw.text((CARD_X1, y), "轮次边界", font=font(14, bold=True), fill=ORANGE, anchor="rm")

    if scene.wrong_insert:
        # 红色括号：工具调用（第 2 条）和它的结果（第 4、5 条）被插话隔开了。
        top, bottom = _card_y(1) + CARD_HEIGHT / 2, _card_y(4) + CARD_HEIGHT / 2
        draw.line([(30, top), (24, top), (24, bottom), (30, bottom)], fill=RED, width=3)
        draw.text(
            (CARD_X1 - 8, _card_y(2) + CARD_HEIGHT / 2),
            "× 400",
            font=font(18, bold=True),
            fill=RED,
            anchor="rm",
        )

    _draw_panel(draw, MODEL_BOX, "模型")
    _draw_status(draw, MODEL_BOX, scene.model_status, scene.model_progress, PURPLE)
    _draw_panel(draw, TOOL_BOX, "工具")
    _draw_status(draw, TOOL_BOX, scene.tool_status, scene.tool_progress, GREEN)

    _draw_panel(draw, INBOX_BOX, "收件箱（asyncio.Queue）")
    if scene.inbox:
        for i, text in enumerate(scene.inbox):
            card = Card("待处理", text, ORANGE)
            _draw_card(draw, card, INBOX_BOX[0] + 14, INBOX_BOX[1] + 40 + i * 44, SMALL_CARD_WIDTH)
    else:
        draw.text(
            (INBOX_BOX[0] + 14, INBOX_BOX[1] + 58), "（空）", font=font(16), fill=GRAY, anchor="lm"
        )

    _draw_panel(draw, USER_BOX, "用户")
    if scene.user_text:
        draw.rounded_rectangle(
            (USER_BOX[0] + 14, USER_BOX[1] + 38, USER_BOX[2] - 14, USER_BOX[1] + 74),
            radius=8,
            fill=WHITE,
            outline=BLUE,
            width=2,
        )
        draw.text(
            (USER_BOX[0] + 26, USER_BOX[1] + 56),
            scene.user_text + "▏",
            font=font(16),
            fill=INK,
            anchor="lm",
        )

    if scene.flying is not None:
        card, x, y = scene.flying
        _draw_card(draw, card, x, y, SMALL_CARD_WIDTH)

    caption_bar(image, scene.caption, CAPTION_BOX)
    return image


# ---------------------------------------------------------------- 帧序列


def _fly(
    base: SteerScene, card: Card, start: tuple[float, float], end: tuple[float, float], steps: int
) -> Iterator[SteerScene]:
    for i in range(1, steps + 1):
        t = ease(i / steps)
        x = start[0] + (end[0] - start[0]) * t
        y = start[1] + (end[1] - start[1]) * t
        yield replace(base, flying=(card, x, y))


def build_frames() -> list[Frame]:
    frames: list[Frame] = []

    def add(scene: SteerScene, ms: int = 90) -> None:
        frames.append(Frame(render(scene), ms))

    # ① 发请求：输入封好。
    scene = SteerScene(
        history=(USER_TASK,),
        caption="① Loop 把对话历史发给模型。请求一旦发出，输入就封好了，模型中途听不到任何新消息。",
        model_status="收到请求（输入已封好）",
        model_progress=0.0,
    )
    add(scene, 2200)

    # ② 模型思考中，用户开始输入。
    progress = 0.0
    caption = "② 模型思考时，用户发来一条新消息。"
    for i in range(len(MESSAGE) + 4):
        progress += 0.025
        typed = MESSAGE[: max(i - 3, 0)]
        scene = replace(
            scene,
            caption=caption,
            model_status="思考中" + "." * (i % 4),
            model_progress=progress,
            user_text=typed,
        )
        add(scene, 110)
    add(scene, 500)

    # ③ 消息飞进收件箱。
    start = (USER_BOX[0] + 14, USER_BOX[1] + 37)
    end = (INBOX_BOX[0] + 14, INBOX_BOX[1] + 40)
    sending = replace(scene, user_text="", caption="③ 模型听不到，消息先放进收件箱排队。")
    for flying in _fly(sending, Card("待处理", MESSAGE, ORANGE), start, end, 10):
        add(flying, 60)
    scene = replace(sending, inbox=(MESSAGE,))
    for i in range(10):
        progress += 0.035
        add(replace(scene, model_status="思考中" + "." * (i % 4), model_progress=progress), 110)

    # ④ 模型返回工具调用。
    scene = replace(
        scene,
        history=(USER_TASK, CALL),
        model_status="已返回：要调用 2 个工具",
        model_progress=None,
        caption="④ 模型返回：要调用 read_file 和 run_tests 两个工具。",
    )
    add(scene, 2000)

    # 错误示范：现在就插进去。
    wrong = replace(
        scene,
        history=(
            USER_TASK,
            CALL,
            replace(INJECTED, style="ghost"),
            Card("", "工具结果 read_file（稍后写入）", GRAY, style="pending"),
            Card("", "工具结果 run_tests（稍后写入）", GRAY, style="pending"),
        ),
        wrong_insert=True,
        caption=(
            "× 错误做法：现在就插入，工具调用和它的结果被隔开，下一次请求会被 API 拒绝（400）。"
        ),
    )
    add(wrong, 3200)

    # ⑤ 执行工具，结果紧跟工具调用写入历史。
    caption = "⑤ 执行工具，结果紧跟在工具调用后面写入历史。收件箱里的消息继续等待。"
    for tool, result in (("read_file", RESULT_A), ("run_tests", RESULT_B)):
        for i in range(1, 11):
            scene = replace(
                scene,
                caption=caption,
                model_status="空闲",
                tool_status=f"执行 {tool}" + "." * (i % 4),
                tool_progress=i / 10,
            )
            add(scene, 90)
        scene = replace(
            scene, history=(*scene.history, result), tool_status="空闲", tool_progress=None
        )
        add(scene, 600)

    # ⑥ 轮次边界。
    scene = replace(
        scene,
        boundary_after=3,
        caption="⑥ 轮次边界：这一批工具结果都写完了，现在插入是安全的。",
    )
    add(scene, 2400)

    # ⑦ 从收件箱取出，飞到历史末尾。
    start = (INBOX_BOX[0] + 14, INBOX_BOX[1] + 40)
    end = (CARD_X0, _card_y(4))
    draining = replace(
        scene,
        inbox=(),
        caption="⑦ 从收件箱一次取出全部消息，加上【中途补充】标记，追加到历史末尾。",
    )
    for flying in _fly(draining, INJECTED, start, end, 12):
        add(flying, 60)
    scene = replace(draining, history=(*draining.history, INJECTED))
    add(scene, 1800)

    # ⑧ 第 2 次调用模型。
    caption = "⑧ 第 2 次调用模型：这一次的输入里有了用户的新要求。"
    for i in range(14):
        scene = replace(
            scene,
            caption=caption,
            boundary_after=None,
            model_status="思考中" + "." * (i % 4),
            model_progress=(i + 1) / 14,
        )
        add(scene, 100)

    # ⑨ 模型调整计划。
    scene = replace(
        scene,
        history=(*scene.history, REPLY),
        model_status="已返回",
        model_progress=None,
        caption="⑨ 模型看到补充，调整计划继续干活。已经完成的工具调用一点也没浪费。",
    )
    add(scene, 3500)
    return frames


if __name__ == "__main__":
    save_gif(build_frames(), ASSETS_DIR / "q007" / "steering.gif")
