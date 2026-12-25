"""
生成 Q007 的动画一：用 request body 里的 messages 数组，演示插话（steering）全流程。

所属阶段：文档配套工具（问答笔记 Q007，见 DECISIONS D017）
解决的坑：
  - 抽象的"对话卡片"看不出底层协议约束；直接展示 POST /v1/chat/completions 的
    messages JSON（role / tool_calls / tool_call_id），一眼就能看懂为什么中途改不了
    Request #1、为什么插在 tool_calls 和 tool 之间会报 400、以及轮次边界在哪里。
设计要点：
  - 左边模拟真实的 request body（messages 数组），右上角显示当前处于"Request #1 已发出锁死"
    还是"本地组装 Request #2"，右边是模型 API、本地工具、收件箱、用户输入四个状态面板。
  - 帧序列在 build_frames() 里按"讲故事"的顺序组织，改流程只需要改这里。
业界参考：
  - OpenAI Chat Completions 协议：带 tool_calls 的 assistant 后必须紧跟对应 tool_call_id
    的 tool 消息，否则返回 400。
  - Claude Code、Codex CLI（steer）：在工具结果写完后的轮次边界注入用户新消息。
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

WIDTH, HEIGHT = 1000, 610
REQ_BOX = (20, 60, 616, 526)
JSON_BOX = (32, 102, 604, 514)
ITEM_X0, ITEM_X1 = 44, 592
ITEM_TOP = 132
ITEM_GAP = 10
BOUNDARY_GAP = 26
MODEL_BOX = (632, 60, 980, 166)
TOOL_BOX = (632, 178, 980, 282)
INBOX_BOX = (632, 294, 980, 404)
USER_BOX = (632, 416, 980, 526)
CAPTION_BOX = (20, 540, 980, 598)
FLY_CARD_WIDTH = 320
MESSAGE = "改用 Python 3.12"


@dataclass(frozen=True)
class JsonItem:
    """messages 数组里的一条 JSON 元素（不含尾逗号，绘制时按数组位置自动补逗号）。

    style：normal 正常 / ghost 错误插入（红框）/ pending 尚未写入的灰色占位。
    """

    lines: tuple[str, ...]
    color: str
    style: str = "normal"
    badge: str = ""

    @property
    def height(self) -> int:
        return 34 if len(self.lines) == 1 else 52


@dataclass(frozen=True)
class SteerScene:
    messages: tuple[JsonItem, ...]
    caption: str
    req_title: str = "POST /v1/chat/completions · Request #1"
    req_badge: tuple[str, str] = ("已 POST 发出（锁死）", BLUE)
    model_status: str = "空闲"
    model_note: str = ""
    model_progress: float | None = None
    tool_status: str = "空闲"
    tool_progress: float | None = None
    inbox: tuple[str, ...] = ()
    user_text: str = ""
    boundary_after: int | None = None
    """在第几条 messages 下方画"轮次边界"虚线。"""
    wrong_insert: bool = False
    flying: tuple[JsonItem, float, float] | None = None
    """正在飞行的卡片和它当前的左上角坐标。"""


MSG_USER = JsonItem(('{"role": "user", "content": "帮我修测试"}',), BLUE)
MSG_CALL = JsonItem(
    (
        '{"role": "assistant", "tool_calls": [',
        '  {"id":"c1","name":"read_file"}, {"id":"c2","name":"run_tests"}]}',
    ),
    PURPLE,
)
MSG_TOOL_A = JsonItem(('{"role": "tool", "tool_call_id": "c1", "content": "源码…"}',), GREEN)
MSG_TOOL_B = JsonItem(('{"role": "tool", "tool_call_id": "c2", "content": "3 failed"}',), GREEN)
MSG_INJECT = JsonItem((f'{{"role": "user", "content": "【中途补充】{MESSAGE}"}}',), ORANGE)
MSG_INJECT_BAD = JsonItem(
    (f'{{"role": "user", "content": "{MESSAGE}"}}',),
    ORANGE,
    style="ghost",
    badge="× 400",
)
MSG_REPLY = JsonItem(('{"role": "assistant", "content": "好的，按 Python 3.12 修改…"}',), PURPLE)
PENDING_C1 = JsonItem(
    ('{"role": "tool", "tool_call_id": "c1", ...}  // 稍后写入',), GRAY, "pending"
)
PENDING_C2 = JsonItem(
    ('{"role": "tool", "tool_call_id": "c2", ...}  // 稍后写入',), GRAY, "pending"
)


# ---------------------------------------------------------------- 布局与绘制


def _item_tops(messages: tuple[JsonItem, ...], *, wide_after: int | None) -> list[int]:
    """计算每条消息卡片的 y 起点。正常流程里在轮次边界处预留宽缝，避免边界显隐时卡片跳动。"""
    tops: list[int] = []
    y = ITEM_TOP
    for index, item in enumerate(messages):
        tops.append(y)
        gap = BOUNDARY_GAP if wide_after is not None and index == wide_after else ITEM_GAP
        y += item.height + gap
    return tops


def _draw_pill(
    draw: ImageDraw.ImageDraw, right_x: float, center_y: float, text: str, color: str
) -> None:
    """右对齐的圆角小胶囊标签。"""
    width = draw.textlength(text, font=font(12, bold=True)) + 16
    x0, y0, x1, y1 = right_x - width, center_y - 11, right_x, center_y + 11
    draw.rounded_rectangle((x0, y0, x1, y1), radius=11, fill=color)
    draw.text(((x0 + x1) / 2, center_y), text, font=font(12, bold=True), fill=WHITE, anchor="mm")


def _draw_item(
    draw: ImageDraw.ImageDraw,
    item: JsonItem,
    x0: float,
    y0: float,
    width: float,
    *,
    trailing_comma: bool = False,
) -> None:
    x1, y1 = x0 + width, y0 + item.height
    if item.style == "pending":
        draw.rounded_rectangle((x0, y0, x1, y1), radius=7, fill="#FAFAFA", outline=GRAY, width=2)
        draw.text(
            (x0 + 10, y0 + item.height / 2), item.lines[0], font=font(13), fill=GRAY, anchor="lm"
        )
        return

    outline = RED if item.style == "ghost" else item.color
    bg = tint(RED, 0.10) if item.style == "ghost" else tint(item.color, 0.11)
    draw.rounded_rectangle((x0, y0, x1, y1), radius=7, fill=bg, outline=outline, width=2)
    # 左侧色条，一眼区分 user / assistant / tool / 中途补充。
    draw.rounded_rectangle((x0, y0, x0 + 6, y1), radius=3, fill=outline)

    suffix = "," if trailing_comma else ""
    if len(item.lines) == 1:
        text = item.lines[0] + suffix
        draw.text((x0 + 14, y0 + item.height / 2), text, font=font(13), fill=INK, anchor="lm")
    else:
        draw.text((x0 + 14, y0 + 17), item.lines[0], font=font(13), fill=INK, anchor="lm")
        draw.text((x0 + 14, y0 + 36), item.lines[1] + suffix, font=font(13), fill=INK, anchor="lm")

    if item.badge:
        _draw_pill(draw, x1 - 8, y0 + item.height / 2, item.badge, RED)


def _draw_panel(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], title: str) -> None:
    draw.rounded_rectangle(box, radius=12, fill=PANEL, outline=LINE, width=2)
    draw.text((box[0] + 14, box[1] + 18), title, font=font(15, bold=True), fill=INK, anchor="lm")


def _draw_status(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    status: str,
    progress: float | None,
    color: str,
    note: str = "",
) -> None:
    active = status != "空闲"
    draw.text(
        (box[0] + 14, box[1] + 46),
        status,
        font=font(16),
        fill=color if active else MUTED,
        anchor="lm",
    )
    if note:
        draw.text((box[0] + 14, box[1] + 70), note, font=font(13), fill=MUTED, anchor="lm")
    if progress is not None:
        x0, y0, x1, y1 = box[0] + 14, box[3] - 20, box[2] - 14, box[3] - 10
        draw.rounded_rectangle((x0, y0, x1, y1), radius=5, fill=LINE)
        draw.rounded_rectangle((x0, y0, x0 + (x1 - x0) * progress, y1), radius=5, fill=color)


def render(scene: SteerScene) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), WHITE)
    draw = ImageDraw.Draw(image)
    draw.text(
        (WIDTH / 2, 30),
        "插话（steering）：request body 里的 messages 怎么一步步变化",
        font=font(21, bold=True),
        fill=INK,
        anchor="mm",
    )

    # 左侧：Request Body（JSON）面板
    _draw_panel(draw, REQ_BOX, scene.req_title)
    badge_text, badge_color = scene.req_badge
    _draw_pill(draw, REQ_BOX[2] - 12, REQ_BOX[1] + 18, badge_text, badge_color)

    draw.rounded_rectangle(JSON_BOX, radius=8, fill=WHITE, outline=LINE, width=1)
    draw.text((ITEM_X0, 117), '{"messages": [', font=font(13, bold=True), fill=MUTED, anchor="lm")

    wide_after = None if scene.wrong_insert else 3
    tops = _item_tops(scene.messages, wide_after=wide_after)
    last_index = len(scene.messages) - 1
    for index, (item, y) in enumerate(zip(scene.messages, tops, strict=True)):
        _draw_item(draw, item, ITEM_X0, y, ITEM_X1 - ITEM_X0, trailing_comma=index < last_index)

    if scene.boundary_after is not None and scene.boundary_after < len(tops):
        bottom_of_item = tops[scene.boundary_after] + scene.messages[scene.boundary_after].height
        y = bottom_of_item + BOUNDARY_GAP / 2
        dashed_line(draw, (ITEM_X0, y), (ITEM_X1 - 196, y), fill=ORANGE, width=3)
        draw.text(
            (ITEM_X1, y),
            "轮次边界（c1、c2 已配齐）",
            font=font(13, bold=True),
            fill=ORANGE,
            anchor="rm",
        )

    # 闭括号紧跟最后一条下方；若最后一条下方刚好画着轮次边界，就让出边界的高度避免重叠。
    if scene.messages:
        extra = BOUNDARY_GAP + 10 if scene.boundary_after == last_index else 16
        close_y = tops[-1] + scene.messages[-1].height + extra
    else:
        close_y = ITEM_TOP + 10
    draw.text((ITEM_X0, close_y), "]}", font=font(13, bold=True), fill=MUTED, anchor="lm")

    if scene.wrong_insert and len(tops) >= 5:
        # 红色断线括号：tool_calls（index=1）和它要配对的 tool（index=3, 4）被 user 隔开了。
        top = tops[1] + scene.messages[1].height / 2
        bottom = tops[4] + scene.messages[4].height / 2
        draw.line([(40, top), (35, top), (35, bottom), (40, bottom)], fill=RED, width=3)

    # 右侧四个状态面板
    _draw_panel(draw, MODEL_BOX, "模型 API（服务端）")
    _draw_status(
        draw, MODEL_BOX, scene.model_status, scene.model_progress, PURPLE, note=scene.model_note
    )
    _draw_panel(draw, TOOL_BOX, "本地工具执行")
    _draw_status(draw, TOOL_BOX, scene.tool_status, scene.tool_progress, GREEN)

    _draw_panel(draw, INBOX_BOX, "本地收件箱（asyncio.Queue）")
    if scene.inbox:
        for i, text in enumerate(scene.inbox):
            card = JsonItem((f'待注入："{text}"',), ORANGE)
            _draw_item(draw, card, INBOX_BOX[0] + 14, INBOX_BOX[1] + 44 + i * 42, FLY_CARD_WIDTH)
    else:
        draw.text(
            (INBOX_BOX[0] + 14, INBOX_BOX[1] + 62), "（空）", font=font(15), fill=GRAY, anchor="lm"
        )

    _draw_panel(draw, USER_BOX, "用户（中途发消息）")
    if scene.user_text:
        draw.rounded_rectangle(
            (USER_BOX[0] + 14, USER_BOX[1] + 42, USER_BOX[2] - 14, USER_BOX[1] + 80),
            radius=8,
            fill=WHITE,
            outline=BLUE,
            width=2,
        )
        draw.text(
            (USER_BOX[0] + 24, USER_BOX[1] + 61),
            scene.user_text + "▏",
            font=font(15),
            fill=INK,
            anchor="lm",
        )

    if scene.flying is not None:
        item, x, y = scene.flying
        _draw_item(draw, item, x, y, FLY_CARD_WIDTH)

    caption_bar(image, scene.caption, CAPTION_BOX)
    return image


# ---------------------------------------------------------------- 帧序列


def _fly(
    base: SteerScene,
    item: JsonItem,
    start: tuple[float, float],
    end: tuple[float, float],
    steps: int,
) -> Iterator[SteerScene]:
    for i in range(1, steps + 1):
        t = ease(i / steps)
        x = start[0] + (end[0] - start[0]) * t
        y = start[1] + (end[1] - start[1]) * t
        yield replace(base, flying=(item, x, y))


def build_frames() -> list[Frame]:
    frames: list[Frame] = []

    def add(scene: SteerScene, ms: int = 90) -> None:
        frames.append(Frame(render(scene), ms))

    # ① 发 Request #1：请求体已锁死。
    scene = SteerScene(
        messages=(MSG_USER,),
        req_title="POST /v1/chat/completions · Request #1",
        req_badge=("已 POST 发出（锁死）", BLUE),
        model_status="收到 Request #1",
        model_note="这次的 messages 已经发出，中途改不了",
        model_progress=0.0,
        caption="① 发 Request #1：POST 一发出，里面的 messages 就锁死了，模型中途听不到新消息。",
    )
    add(scene, 2400)

    # ② 模型思考中，用户打字。
    progress = 0.0
    caption = "② 模型正在推理 Request #1，此时用户突然补充了一条新要求。"
    for i in range(len(MESSAGE) + 4):
        progress += 0.025
        typed = MESSAGE[: max(i - 3, 0)]
        scene = replace(
            scene,
            caption=caption,
            model_status="思考中" + "." * (i % 4),
            model_note="看不到用户刚打的字",
            model_progress=progress,
            user_text=typed,
        )
        add(scene, 110)
    add(scene, 500)

    # ③ 消息先进本地收件箱。
    start = (USER_BOX[0] + 14, USER_BOX[1] + 42)
    end = (INBOX_BOX[0] + 14, INBOX_BOX[1] + 44)
    sending = replace(
        scene,
        user_text="",
        caption="③ 改不了已发出的 Request #1，框架先把用户消息存进本地收件箱。",
    )
    for flying in _fly(sending, JsonItem((f'待注入："{MESSAGE}"',), ORANGE), start, end, 10):
        add(flying, 60)
    scene = replace(sending, inbox=(MESSAGE,))
    for i in range(10):
        progress += 0.035
        add(replace(scene, model_status="思考中" + "." * (i % 4), model_progress=progress), 110)

    # ④ 收到 Response #1，开始在本地组装 Request #2。
    scene = replace(
        scene,
        messages=(MSG_USER, MSG_CALL),
        req_title="POST /v1/chat/completions · 准备 Request #2",
        req_badge=("本地组装中", PURPLE),
        model_status="已返回 Response #1",
        model_note="要求调用 c1（read_file）、c2（run_tests）",
        model_progress=None,
        caption="④ 收到 Response #1：assistant 带了 tool_calls [c1, c2]，追加进 messages。",
    )
    add(scene, 2300)

    # ❌ 错误示范：此时直接把 user 塞进来会 400。
    wrong = replace(
        scene,
        messages=(MSG_USER, MSG_CALL, MSG_INJECT_BAD, PENDING_C1, PENDING_C2),
        req_badge=("非法 messages → 400", RED),
        wrong_insert=True,
        caption="× 错误：assistant(tool_calls) 后必须紧跟 tool，中间插 user 会报 400。",
    )
    add(wrong, 3500)

    # ⑤ 执行两个工具，按 id 补齐两条 role: "tool"。
    caption = '⑤ 先老实跑完工具，把 c1、c2 对应的两条 role: "tool" 紧跟在 assistant 后面。'
    for tool_name, item in (("c1: read_file", MSG_TOOL_A), ("c2: run_tests", MSG_TOOL_B)):
        for i in range(1, 11):
            scene = replace(
                scene,
                caption=caption,
                model_status="空闲",
                model_note="等待下一次 POST",
                tool_status=f"执行 {tool_name}" + "." * (i % 4),
                tool_progress=i / 10,
            )
            add(scene, 90)
        scene = replace(
            scene, messages=(*scene.messages, item), tool_status="空闲", tool_progress=None
        )
        add(scene, 650)

    # ⑥ 轮次边界。
    scene = replace(
        scene,
        boundary_after=3,
        req_badge=("轮次边界 · 可安全注入", ORANGE),
        caption="⑥ 轮次边界：c1、c2 的 tool_call_id 全部配齐！现在往 messages 末尾加 user 合法。",
    )
    add(scene, 2500)

    # ⑦ 从收件箱取出，追加到 Request #2 的 messages 末尾。
    target_y = _item_tops((*scene.messages, MSG_INJECT), wide_after=3)[4]
    start = (INBOX_BOX[0] + 14, INBOX_BOX[1] + 44)
    end = (ITEM_X0, float(target_y))
    draining = replace(
        scene,
        inbox=(),
        caption='⑦ 从收件箱取出消息，包装成 role: "user" 追加到 messages 数组末尾。',
    )
    flying_card = JsonItem((f'{{"role": "user", "content": "{MESSAGE}"}}',), ORANGE)
    for flying in _fly(draining, flying_card, start, end, 12):
        add(flying, 60)
    scene = replace(draining, messages=(*draining.messages, MSG_INJECT))
    add(scene, 2000)

    # ⑧ 发出 Request #2。
    caption = "⑧ POST 发出 Request #2：这一次的 messages 里已经带上用户的【中途补充】了！"
    for i in range(14):
        scene = replace(
            scene,
            caption=caption,
            req_title="POST /v1/chat/completions · Request #2",
            req_badge=("已 POST 发出", BLUE),
            boundary_after=None,
            model_status="思考中" + "." * (i % 4),
            model_note="这次看到了工具结果 + 中途补充",
            model_progress=(i + 1) / 14,
        )
        add(scene, 100)

    # ⑨ 模型按新要求响应，追加进历史。
    scene = replace(
        scene,
        messages=(*scene.messages, MSG_REPLY),
        req_title="对话历史（已追加 Response #2）",
        req_badge=("Response #2 已返回", GREEN),
        model_status="已返回 Response #2",
        model_note="已按 Python 3.12 调整计划",
        model_progress=None,
        caption="⑨ 模型顺着已做完的 read_file / run_tests 结果改用 Python 3.12，一点没白干！",
    )
    add(scene, 3600)
    return frames


if __name__ == "__main__":
    save_gif(build_frames(), ASSETS_DIR / "q007" / "steering.gif")
