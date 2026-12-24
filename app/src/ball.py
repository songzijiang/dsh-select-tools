# -*- coding: utf-8 -*-
"""悬浮球：常驻屏幕右沿的小球 + 点开的对话面板。

与「划词工具栏」的分工：那个是"选中文字后临时弹出"，这个是**常驻**的 ——
随手点开就能和模型说话，聊出来的内容可以一键「联系大肥鱼」交给 dsh 继续。

实现上是本进程里的两个 Qt 窗口：球（自绘圆形）与面板（复用 FloatingWindow 卡片）。
**不引入 dsh-orb 那套独立 Electron helper**（那要首次下载 124–150 MB 运行时，
而它的主要价值 Computer Use 这一版并不需要），所以零新增依赖、零额外进程。

对话走本进程已有的 DeepSeek 客户端（client.run_chat）：
  · 不接 dsh 会话 —— 球里的对话不进侧栏；
  · **有历史** —— 最近 N 条（默认 10）落在数据目录的 ball-chats.json 里，
    面板上的「历史」可以切回去接着聊；想交给 dsh 就点「联系大肥鱼」。
  · **划词工具栏的「对话」每次新开一条**（2026-11-11 用户要求）：不接着上一次
    的对话窗口继续，旧对话照样进历史。面板上的「＋ 新建」是同一个 `new_session()`。
"""
from __future__ import annotations

import ctypes
import html as _html
import json
import math
import time
import uuid
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImageReader,
    QLinearGradient,
    QMovie,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import config, styles
from .components import FloatingWindow, GradientButton, StyledMenu
from .utils import clamp_rect, logger, markdown_to_html, screen_available_rect

#: 球的直径（逻辑像素）。屏幕边常驻的入口，尺寸够点得着。
#: 头像素材 app/assets/orb-avatar.gif 是 192×208，`_load_avatar` 从里面取头肩方形 128×128。
#: 球是**窗口内自绘**的：静止时内缩 :data:`BALL_INSET_REST`、鼠标移上来放大到
#: :data:`BALL_INSET_HOVER`（画笔留白，见 `_ball_rect`）。BALL_SIZE=100 时静止显示区
#: 84px、悬停 94px（缩放 0.66×→0.73×，都还清晰），132 则是素材原始像素 1:1 的上限。
#: 留白不只为描边：悬停的弹跳、思考的点头、闲置的呼吸都在那几像素里活动，
#: 四角剩的透明区还用来放"角色状态"小标记（思考时轮流亮的三点，见 `_paint_role_decor`）。
#: 头像素材现已升级为 240×240 高清透明 WebP，BALL_SIZE_MAX=260 时静止显示区 208px、
#: 悬停 228px，仍落在 240px 原始分辨率的 1:1 锐利区间内。
#: （历史：56 → 68 → 2026-10-12 试 84 → 试 132 → 默认 100；上限 132 → 260。）
#: 头像、气泡锚点、面板位置都按它算，改这里即可整体跟随。
BALL_SIZE = 100
BALL_SIZE_MIN = 76
BALL_SIZE_MAX = 260
BALL_OPACITY_MIN = 70
BALL_OPACITY_MAX = 100

#: 悬浮球外观样式预设：(配置值, 名称, 简短说明)
BALL_STYLE_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("crystal", "海洋水晶球", "菲涅尔玻璃底晕 + 穹顶反光 + 双层珍珠框（默认）"),
    ("halo", "流光星环", "纯透明背景 + 柔和呼吸光晕 + 珍珠细环"),
    ("candy", "糖果波波", "柔和粉彩果冻底 + Q 弹糖果亮边 + 双圆反光"),
    ("minimal", "极简无框", "纯净透明角色本体，悬停时仅现极淡微光"),
)

#: 悬浮球主题配色预设：(配置值, 名称, 预览色)
BALL_COLOR_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("auto", "随心情自动", "#5AA8FF"),
    ("ocean", "深海蔚蓝", "#5AA8FF"),
    ("sakura", "樱花蜜桃", "#FF7EB3"),
    ("mint", "薄荷青绿", "#34C7B4"),
    ("amber", "暖香琥珀", "#F5AE3B"),
    ("lavender", "星云薰衣草", "#9B8CFF"),
)
BALL_COLOR_HEX: dict[str, str] = {k: h for k, _n, h in BALL_COLOR_CHOICES if k != "auto"}

#: 球是**常驻**在屏幕边上的：光有"悬停反应"不够，得一眼看出它现在在干嘛。
#: 三个状态（2026-10-12 加）：
#:   · 闲置 → 慢呼吸 + 略微下沉（打瞌睡）；
#:   · 鼠标悬停 → 兴奋（放大 + 弹跳 + 轻摆 + 动图加速 + 柔光）；
#:   · dsh 有任务在跑 / 球里正等回音 → 思考（轻微点头 + 头顶三个点轮流亮）。
#: 状态只影响**绘制**（尺寸按内缩量插值 + 垂直偏移 + 叠加的小标记），
#: 不动窗口几何，也不影响气泡锚点/面板位置的计算。
MOOD_IDLE = "idle"
MOOD_THINKING = "thinking"
#: 悬停（兴奋）优先级最高：鼠标在球上时永远表现为兴奋，不看 mood。
BALL_ROLE_TICK_MS = 16          #: 角色节拍（~60fps）：100×100 小窗口开销极低，呼吸/摇摆/粒子丝滑无拍频
#: —— 闲置（打瞌睡）——
BALL_IDLE_SPEED = 100           #: 头像动图速度（%）：保持 24~30fps 原生流畅节奏
BALL_IDLE_SINK = 1.4            #: 整体下沉（px）：比"立正"稍微塌一点
BALL_IDLE_BREATH = 1.1          #: 呼吸起伏幅度（px）
BALL_IDLE_BREATH_S = 3.6        #: 呼吸周期（秒）
#: —— 思考（干活中）——
BALL_THINK_SPEED = 100          #: 头像动图速度（%）：素材原节奏（托下巴那套本身就不快）
BALL_THINK_NOD = 1.5            #: 点头幅度（px）
BALL_THINK_NOD_S = 1.6          #: 点头周期（秒）
#: "在干活"（跑工具/写正文）时的节奏：又快又小的颠簸，配上"原地小跑"那套动作，
#: 让"在忙"和"干等"一眼分得开（头肩特写里看不清腿部动作，靠这个补）。
BALL_BUSY_BOUNCE = 1.3          #: 颠簸幅度（px）
BALL_BUSY_BOUNCE_S = 0.42       #: 颠簸周期（秒）
BALL_THINK_DOTS = 3             #: 头顶轮流亮的小点个数
BALL_THINK_DOT_S = 1.5          #: 一个点从暗到亮再暗的周期（秒）

#: 鼠标移上来时的"角色反应"：放大 + 上浮 + 轻微摇摆 + 动图加速。
#: 这些是视觉参数，不影响窗口尺寸（球始终画在 BALL_SIZE 的窗口内，所以贴屏幕边
#: 也不会被裁），也不影响气泡锚点/面板位置的计算。
#: 注意：BALL_GLOW_PAD 为外层柔光与高光描边留足安全余量，`_ball_rect` 会把
#: 上浮/摇摆严格夹在 `inset - BALL_GLOW_PAD` 内，根治顶部/左右描边被窗口边界切平的问题。
BALL_INSET_REST = 10.0       #: 静止时球体离窗口边的留白（px）→ 直径 80
BALL_INSET_HOVER = 6.2       #: 悬停时留白（px）→ 直径 87.6（留足安全区给上浮、柔光与果冻弹跳）
BALL_GLOW_PAD = 4.5          #: 外圈柔光、描边与果冻弹跳的最大外扩安全留白（px），杜绝任何裁切
BALL_HOVER_MS = 180          #: 放大/回落的动画时长
BALL_HOVER_TICK_MS = 16      #: 悬停期间摇摆的重绘节拍（~60fps，只在悬停时跑）
BALL_HOVER_LIFT = 2.0        #: 悬停时整体上浮（px）：像"凑过来看你"
BALL_HOVER_SWAY = 1.3        #: 悬停时左右轻摆幅度（px）
BALL_HOVER_SWAY_STEP = 0.09  #: 每拍的相位增量（配合 60fps 保持优雅摇摆频率）
BALL_HOVER_HOP = 1.5         #: 悬停时上下弹跳幅度（px）：兴奋起来会蹦一下
BALL_HOVER_HOP_S = 0.9       #: 弹跳周期（秒）
BALL_HOVER_SPEED = 120       #: 悬停时头像动图的播放速度（百分比）：挥手挥得欢一点
#: ---- 生动交互参数 ----
BALL_SLEEP_AFTER_S = 48.0    #: 闲置且无交互多久后进入深度熟睡（吹鼻涕泡）
BALL_PAT_MIN_TRAVEL = 26.0   #: 鼠标在头顶区域水平滑动多少像素计为一次摸头
BALL_PAT_MIN_REVERSALS = 2   #: 水平往复换向多少次触发摸头杀
BALL_PAT_WINDOW_S = 1.6      #: 摸头手势累计有效时间窗（秒）
BALL_PAT_COOLDOWN_S = 2.6    #: 连续摸头触发的最小间隔（秒）
BALL_INTERACT_MS = 3200      #: 互动表情（摸头 / 戳脸 / 投喂）持续时长（毫秒）
BALL_ACTION_DOCK_DELAY_MS = 420  #: 悬停多久后淡出迷你互动条（毫秒）
BALL_ACTION_DOCK_HIDE_MS = 240   #: 鼠标离开球与互动条多久后自动收起（毫秒）
#: 面板尺寸
PANEL_WIDTH = 400
PANEL_HEIGHT = 520
#: 球与面板之间的间距
PANEL_GAP = 12
#: 拖动判定阈值：小于它就当成"单击"
DRAG_MIN_DIST = 4

#: ---- 靠边收起（2026-12-01 用户要求：悬浮球增加靠边收起）----
#: 拖到屏幕左/右边缘、球体真的碰到边才**吸附贴边**，并收起成一条**贴着边缘的竖条**（球不缩小、
#: 也不显示）；鼠标移到条上（或条附近）**用动画**展开成整球，鼠标离开再动画收成条。
#: 单击照旧打开面板。开关是配置项 `ball_edge_dock`（右键菜单里可勾选）。
#: 形态与动画：
#:   · 收起 = 条（BAR_W × BAR_H，圆角、品牌色），窗口就是条本身，x 贴住边缘；
#:   · 展开 = 球（BALL_SIZE×BALL_SIZE），窗口左边/右边仍然贴住那条边，纵向中心不动；
#:   · 过渡 0…1 由 `_dock_progress` 表示，`DOCK_ANIM_MS` 内做圆角插值 + 交叉淡入淡出：
#:     条淡出、球淡入，窗口尺寸同步从条的尺寸长到整球（看起来像条"涨开"成球）。
#: 2026-12-01 现场反馈迭代过四轮：16px 一条缝（看不见）→ 40px 裁弧（像被啃掉一块）→
#: 半个球（仍嫌丑）→ 完整小球（"不要缩小，要条"）。最终：条 + 动画。
#: 为什么动画这次可以留：以前每帧改窗口尺寸会被 enter/leave 打断重启（"狂抖"）；
#: 现在展开/收起**只由 150ms 的光标轮询决定**（leave 事件不再参与），动画不会被打断。
#: 2026-12-02 用户反馈"只有碰到边上才隐藏，不要靠近就隐藏"：原来按窗口框算 28px 就吸附，
#: 球体离边还有一大截（窗口四周留着 BALL_INSET_REST 的透明留白）就被收成条了。
#: 现在改按**球体画出来的那一块**判定：轮廓真的压到可用区边缘才算"碰到"。
BAR_W = 8                   #: 收起后那条的宽度（px）
BAR_H = 48                  #: 收起后那条的高度（px）
DOCK_TOUCH_PAD = 0          #: 球体轮廓离边缘的允许缝隙（px）：0 = 必须真的碰到才吸附
DOCK_ANIM_MS = 190          #: 条 ↔ 球 的过渡时长（毫秒）
DOCK_HOVER_PAD = 10         #: 收起成条时，光标离条多远也算"移上去了"（px）
DOCK_WATCH_MS = 150         #: 吸附期间轮询真实光标位置的间隔（毫秒）：透明像素不会发 enterEvent

#: ---- 可见性自愈（2026-10-22 用户反馈"悬浮球不是始终在最上方，有时候会被挡住"）----
#: 球的窗口是 layered 透明窗口（Qt.Tool + WA_TranslucentBackground）。现场查过：
#: 窗口标志（WS_VISIBLE / WS_EX_TOPMOST）和 z 序都在、气泡也正常显示，唯独球这块
#: 分层表面是空的 —— WindowFromPoint 在球心命中的是下面的 DSH 主窗口。也就是说
#: 这不是"被别人盖住"，而是它自己没画出来，视觉上才像被挡住。长时间运行、切屏、
#: 显示器/DPI 变化、DSH 重启后都可能出现（本机 3 屏、主屏 100% + 副屏 125%）。
#: 对策：低频自检（窗口几何中心的命中测试），异常时先提回置顶层 + 强制重绘；
#: 还不行就重建 native 窗口 —— 只有重建才会拿到新的 layered surface。
BALL_HEAL_TICK_MS = 2000            #: 自检节拍（毫秒）
BALL_HEAL_FIRST_CHECK_MS = 400      #: 显示后首次自检的延迟（毫秒）：给 Qt 映射/首帧留时间
BALL_HEAL_RECHECK_MS = 150          #: 重绘后复查的延迟（毫秒）
BALL_HEAL_REBUILD_COOLDOWN_S = 20.0 #: 两次重建之间的最小间隔（秒）：别把闪烁变成常态
BALL_HEAL_MISSES_BEFORE_REBUILD = 5 #: 连续这么多个节拍都看不到球才重建（10 秒）：短暂遮挡（开始菜单/任务视图）不该触发闪烁
BALL_HEAL_MAX_REBUILDS = 3          #: 连续重建这么多次还不可见就不再重建
BALL_HEAL_PAUSE_S = 300.0           #: 触发上限后安静多久（秒）再重新自检

#: WindowFromPoint 命中测试用到的 Win32 常量（ctypes 是标准库，不引新依赖）
_GA_ROOT = 2


def _hit_test_top_root(hwnd: int, offset: tuple[int, int] | None = None) -> int:
    """窗口上某点（默认几何中心）里"最上层窗口"的顶层祖先 HWND；判断不了时返回 0。

    为什么不用 Qt 的坐标：多屏混合 DPI 下 Qt 的全局逻辑坐标与屏幕物理像素之间隔着
    一层换算（`ball_pos` 存的就是逻辑坐标，本机 3 屏、系统缩放 125%）。这里直接让
    Win32 用**物理**矩形取中心点、再 WindowFromPoint —— 两边同一坐标系，不受那套
    换算影响，也不会因为缩放写错把正常状态误判成"表面失效"。

    `offset` 是**物理像素**的窗口内偏移（默认取几何中心）。靠边收起时窗口只有 DOCK_PEEK_SIZE
    宽、而且中心点正好落在球体的透明留白上（分层窗口的透明像素不吃鼠标），必须由调用方
    换成球弧里的那几点 —— 见 `BallWidget._heal_hit_points`（透明头像里单点不可靠，用多点采样）。

    返回 0 表示这次没判断出来（API 不可用 / 窗口还没建出来 / offscreen 平台），
    调用方按"正常"处理，绝不会因此触发重建。
    """
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return 0
        dx, dy = offset or ((rect.right - rect.left) // 2, (rect.bottom - rect.top) // 2)
        point = wintypes.POINT(rect.left + int(dx), rect.top + int(dy))
        hit = user32.WindowFromPoint(point)
        if not hit:
            return 0
        root = user32.GetAncestor(hit, _GA_ROOT)
        return int(root or 0)     # c_void_p 的 restype 回来就是 int/None，别取 .value
    except Exception:
        logger.debug("悬浮球命中测试不可用", exc_info=True)
        return 0

#: 球头像素材（app/assets/）。默认是「鲸鱼娘（大肥鱼）」240×240 / 24fps 高清透明动图
#: （`tools/generate_whale_avatars.py` 生成，说明见同目录 orb-avatar.SOURCE.txt）；把素材换掉就换头像。
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
#: 兜底素材：所有状态动图都不在时用它（优先真彩透明 webp，缺失时再退回兼容 gif）。
AVATAR_FILE = "orb-avatar.webp"
AVATAR_FALLBACK_GIF = "orb-avatar.gif"
#: 兴奋（鼠标悬停）那一档的键。它不对应 mood，而是悬停这一实时状态。
AVATAR_HAPPY = "happy"
#: 状态 -> 素材。**小人的动作跟着状态变**（2026-10-12 用户要求），而且每个状态有
#: **两组**动作轮换，不是把一个动作无限重复（2026-10-12 第二轮）：
#:   idle     → 深海呼吸、自然眨眼与浅憩     wait     → 俏皮东张西望、点腮等待
#:   thinking → 手托下巴沉思、思考泡泡       busy     → 元气忙碌操作、旋转齿轮
#:   happy    → 灿烂笑眼、元气挥手           jump     → 雀跃蹦跳、星环彩带（也作"完成欢呼"）
#:   failed   → 委屈垂头、冒汗小乌云（只有"失败/被打断"这种一次性情绪才播）
#: 优先加载真彩 32-bit RGBA 透明 WebP（无 256 色色带与硬边锯齿），同名 .gif 自动兼容回退；
#: 缺哪套就用兜底素材顶上，全缺则退回自绘圆 + 「鱼」字。
AVATAR_STATE_FILES = {
    "idle": "orb-avatar-idle.webp",
    "wait": "orb-avatar-wait.webp",
    "thinking": "orb-avatar-think.webp",
    "busy": "orb-avatar-busy.webp",
    AVATAR_HAPPY: "orb-avatar-happy.webp",
    "jump": "orb-avatar-jump.webp",
    "failed": "orb-avatar-failed.webp",
    "pet": "orb-avatar-pet.webp",
    "poke": "orb-avatar-poke.webp",
    "drag": "orb-avatar-drag.webp",
    "sleep": "orb-avatar-sleep.webp",
    "snack": "orb-avatar-snack.webp",
}
#: 各状态的水晶泡泡主题色（柔和氛围光晕 + 单层珍珠高光环）
AVATAR_THEME_COLORS: dict[str, str] = {
    "idle": "#66B2FF",
    "wait": "#69BCFF",
    "sleep": "#8392E8",
    "thinking": "#7D8CFF",
    "busy": "#36CBB8",
    AVATAR_HAPPY: "#5AA8FF",
    "jump": "#5FB8FF",
    "failed": "#8B9BB8",
    "pet": "#FF80B5",
    "poke": "#FF9B73",
    "drag": "#5BC4FF",
    "snack": "#FFB94E",
}
#: 每套素材的取景微调：`键 -> (x 偏移, y 偏移, 方形边长增量)`。
#: 通用取景是"取上部约 62% 的方形、水平居中"，对大多数动作都合适（动作在脸与下巴附近）；
#: 两套要单独调：
#:   · 挥手：**手举在画面左侧**（素材里手在 x≈23~56），通用取景从 x=32 起、圆边又切一次，
#:     抬手那几帧会被切掉（2026-10-12 用户反馈"手被圆圈挡住 / 根本看不到打招呼"）→
#:     放宽 16px、并往**左**移 8px（上一版误往右移，把角色推到圆的左半边，方向反了）；
#:   · 蹦跳：跳跃时双臂张开得最宽（内容 x∈[5,187]，宽 182），通用取景会把两侧的手都
#:     切掉 → 放宽到 184px 并居中（人小一点，正好显出"跳起来"的位移）。
AVATAR_FRAME_TWEAKS: dict[str, tuple[int, int, int]] = {
    AVATAR_HAPPY: (-8, 0, 16),
    "jump": (0, 0, 56),
}
#: 动作池：每个状态两组动作**轮换**。进入状态先播第一项，每
#: :data:`AVATAR_SWITCH_S` 秒与下一项互换 —— 长期挂着的球不会一直重复同一个动作。
AVATAR_POOLS: dict[str, tuple[str, ...]] = {
    MOOD_IDLE: ("idle", "wait"),
    MOOD_THINKING: ("thinking", "busy"),
    AVATAR_HAPPY: ("happy", "jump"),
}
AVATAR_SWITCH_S = 16.0          #: 闲置 / 思考两组动作多久互换一次
AVATAR_HAPPY_SWITCH_S = 5.0     #: 悬停的池换得快些（悬停通常只有几秒）
#: 情绪动作（一次性）：把"完成""失败"以及摸头/戳脸/投喂演出来，到点自动回到常态动作。
AVATAR_EMOTION_ALIASES = {
    "cheer": "jump",
    "done": "jump",
    "failed": "failed",
    "pet": "pet",
    "poke": "poke",
    "snack": "snack",
    "drag": "drag",
}
AVATAR_EMOTION_MS = 3400        #: 情绪动作播多久


#: 球里对话的系统提示词。与划词的翻译/润色不同：这里是**多轮闲聊/问答**，
#: 所以只要求简洁与中文，不限制结构。
BALL_SYSTEM = (
    "你是一位专业、严谨、表达精炼的 AI 助手，输出使用简体中文。"
    "用户在一个常驻屏幕边上的小窗口里和你连续对话，回答尽量简洁直接；"
    "需要列点时用 Markdown，不要写客套话。"
)

#: 渲染节流（毫秒）：流式 chunk 来得很密，逐条重排 HTML 会拖慢输入
RENDER_THROTTLE_MS = 90

#: 历史对话落盘的文件名（放在数据目录里，与 config.json / history.jsonl 同级）
CHATS_FILE = "ball-chats.json"
#: 单条会话最多保存多少条消息（再长只留最近的，避免文件无限膨胀）
MAX_STORED_MESSAGES = 100
#: 历史里保留多少条**对话**（默认值；配置文件里的 ball_history_limit 可改）
DEFAULT_HISTORY_LIMIT = 10


def _chat_title(messages: list[dict]) -> str:
    """拿首条用户消息的前 20 字当标题。"""
    for item in messages:
        if item.get("role") == "user":
            text = " ".join(str(item.get("content") or "").split())
            if text:
                return text[:20] + ("…" if len(text) > 20 else "")
    return "（未命名）"


def _rows_from_messages(messages: list[dict]) -> list[tuple[str, str]]:
    """把请求用的消息还原成渲染流水。"""
    rows: list[tuple[str, str]] = []
    for item in messages:
        role = item.get("role")
        if role in ("user", "assistant"):
            rows.append((role, str(item.get("content") or "")))
    return rows


class BallChatStore:
    """悬浮球的历史对话：默认保留最近 10 条，落盘在数据目录。

    结构（items[0] 最新）::

        {"version": 1, "active": "<id>", "items": [
            {"id", "title", "created", "updated", "messages": [{role, content}, …]}
        ]}

    只有**说过话**的对话会留下：建了没说话的空条目在保存时被丢掉，
    免得点几下「＋ 新对话」就攒一堆空壳。
    """

    def __init__(self, path: Path, limit: int = DEFAULT_HISTORY_LIMIT):
        self.path = Path(path)
        self.limit = max(1, int(limit or DEFAULT_HISTORY_LIMIT))
        self.items: list[dict] = []
        self.active = ""
        self.load()

    # ------------------------------------------------------------------ 读写
    def load(self) -> None:
        data = None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            data = None                      # 没文件 / 坏文件都从空历史开始
        raw_items = data.get("items") if isinstance(data, dict) else None
        self.items = [
            item for item in (raw_items or [])
            if isinstance(item, dict) and item.get("id") and isinstance(item.get("messages"), list)
        ]
        for chat in self.items:
            chat.setdefault("title", _chat_title(chat["messages"]))
            chat.setdefault("created", 0)
            chat.setdefault("updated", 0)
        self.active = str(data.get("active") or "") if isinstance(data, dict) else ""
        if not self.items:
            self.new_chat(save=False)
        if not self.find(self.active):
            self.active = self.items[0]["id"]
        self.save()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "active": self.active, "items": self.items}
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            logger.warning("保存悬浮球历史失败：%s", self.path, exc_info=True)

    # ------------------------------------------------------------------ 查询
    def find(self, chat_id: str) -> dict | None:
        for chat in self.items:
            if chat.get("id") == chat_id:
                return chat
        return None

    def active_chat(self) -> dict:
        chat = self.find(self.active)
        return chat if chat is not None else self.new_chat(save=False)

    # ------------------------------------------------------------------ 变更
    def new_chat(self, *, save: bool = True) -> dict:
        now = int(time.time())
        chat = {"id": uuid.uuid4().hex[:12], "title": "（未命名）",
                "created": now, "updated": now, "messages": []}
        self.items.insert(0, chat)
        self.active = chat["id"]
        self._prune()
        if save:
            self.save()
        return chat

    def switch(self, chat_id: str) -> dict | None:
        chat = self.find(chat_id)
        if chat is None:
            return None
        self.active = chat_id
        chat["updated"] = int(time.time())
        self.save()
        return chat

    def update_active(self, messages: list[dict]) -> None:
        """把当前这条对话的最新内容写进历史；空对话直接丢掉。"""
        chat = self.find(self.active)
        if chat is None:
            chat = self.new_chat(save=False)
        if not messages:
            self.items = [item for item in self.items if item["id"] != chat["id"]]
            if not self.items:
                self.new_chat(save=False)
            self.active = self.items[0]["id"]
            self.save()
            return
        stored = [dict(m) for m in messages[-MAX_STORED_MESSAGES:]]
        chat["messages"] = stored
        chat["title"] = _chat_title(stored)
        chat["updated"] = int(time.time())
        self._prune()
        self.save()

    def clear_all(self) -> None:
        """清空历史，并留一条空白的新对话。"""
        self.items = []
        self.new_chat()

    def _prune(self) -> None:
        """只保留最近 limit 条（有内容的，外加当前这条空的）。"""
        keep: list[dict] = []
        for chat in self.items:
            if chat["messages"] or chat["id"] == self.active:
                keep.append(chat)
            if len(keep) >= self.limit:
                break
        if keep:
            self.items = keep
        if self.items and not self.find(self.active):
            self.active = self.items[0]["id"]


# ---------------------------------------------------------------- 消息提示气泡
#: 气泡与球之间的空隙、内边距、最大宽度（超宽自动多行折行，不截断省略号）
BUBBLE_GAP = 12
BUBBLE_PAD_H = 12
BUBBLE_PAD_V = 8
BUBBLE_MAX_WIDTH = 340
#: 一叠气泡之间的间距 / 「+N」角标与气泡的间距 / 角标内边距 / 尾巴长度
#: （间距取 4px，与 dsh-pet 的 .bubbleStack gap 一致）
BUBBLE_ROW_GAP = 4
BUBBLE_MORE_GAP = 6
BUBBLE_MORE_PAD = 6
BUBBLE_MORE_WIDTH = 22
BUBBLE_TAIL = 7
#: 默认挂多久（毫秒）
BUBBLE_TTL_MS = 4200
#: 同一场景连续触发时的换句间隔（防刷屏）；不同场景之间不设间隔
VOICE_ROTATE_MS = 1500

#: 消息提示的文案池：按场景分组、每组多条**轮换**（照 dsh-pet 的状态气泡做法：
#: 同一场景持续时不重复同一句，而是按顺序换下一条 —— 纯确定性，好测试）。
#: 选句与风格参考 @linxin666/dsh-pet 的 chatter 词库（MIT）：短、口语、不用 emoji。
BUBBLE_POOLS: dict[str, tuple[str, ...]] = {
    "hello": (
        "我在这儿，随时叫我～",
        "球已就位，点我说话",
        "下潜准备完毕～",
    ),
    "waiting": (
        "呼叫大脑中，请稍等",
        "等一个回音～",
        "灵感正在路上",
    ),
    "done": (
        "回答好啦，点我看看",
        "写完了，来看看？",
        "搞定，收工～",
    ),
    "failed": (
        "哎呀，这回没答上来",
        "出了点岔子，点我看看",
        "半路卡住了，抱歉",
    ),
    "sent_dsh": (
        "已经交给大肥鱼啦",
        "递给 dsh 了，那边接着说",
    ),
    "switched": (
        "切回这一段，接着聊～",
        "旧对话翻出来了",
    ),
    "pet": (
        "呼噜呼噜～头毛都要揉乱啦",
        "嘿嘿，再多摸一会儿也可以哦～",
        "鲸鱼耳都要舒服得翘起来啦",
        "贴贴！今天也要元气满满～",
        "被顺毛了，好感度悄悄 +1～",
    ),
    "poke": (
        "唔！干嘛突然戳我脸呀",
        "腮帮子要被戳扁啦！",
        "欸嘿，再戳我就要鼓成河豚了哦",
        "好痒呀，别逗大肥鱼啦～",
        "嘟嘟——收到一次戳脸信号！",
    ),
    "snack": (
        "哇！是金黄香脆小鱼干！啊呜～",
        "嚼嚼嚼…太好吃啦，幸福冒泡！",
        "谢谢投喂！能量立刻回满～",
        "鲷鱼烧最棒了，分你一半运气～",
        "咔嚓咔嚓，今天干活更有劲啦！",
    ),
    "drag": (
        "哇啊啊慢点拎，要晕鱼啦！",
        "起飞咯～请轻拿轻放呀！",
        "换个风水宝地晒太阳吗？",
        "呜哇，鲸鱼耳兜风啦～",
    ),
    "land": (
        "安全着陆！站稳啦～",
        "新位置视野不错呢～",
        "降落成功，继续守着你！",
    ),
    "wake": (
        "唔…我没睡着！随时待命～",
        "泡泡破掉啦！有什么要帮忙的吗？",
        "揉揉眼，大肥鱼上线啦～",
    ),
    "undock": (
        "哇啊啊被拎出来啦！透明泡泡充气中～",
        "咻——套回透明泡泡，出来兜风啦！",
        "泡泡充气完毕！桌面巡逻模式启动～",
    ),
    "desk_closed": (
        "小组件先收起来啦，我回透明泡泡里陪你～",
        "回到透明泡泡里继续守着你哦～",
    ),
    "fortune": (
        "今日小签：大吉 · 代码一遍过，零报错！",
        "今日小签：上吉 · 灵感像水泡一样冒个不停～",
        "今日小签：顺心 · 记得喝口水，活动下肩膀哦",
        "今日小签：锦鲤 · 卡住的难题马上就有头绪啦",
        "今日小签：甜润 · 效率在线，早点收工犒劳自己～",
        "大肥鱼提醒：划选任何文字都能找我翻译或唠嗑哦",
    ),
}


#: dsh 任务进行中时球旁边的状态气泡节奏（毫秒）：同一场景挂着的时候多久换一句。
#: 与 dsh-pet 的 STATUS_ROTATE_MS 保持一致（那边的气泡也是这样"常驻 + 换句"的）。
DSH_BUBBLE_ROTATE_MS = 4000
#: dsh 的终态场景：留在栈里挂 :data:`DSH_TERMINAL_MS` 后整条撤掉，不参与轮换。
DSH_TERMINAL_SCENES = frozenset({"done", "failed", "interrupted", "maxTokens"})
#: 这些场景说明"**正在干活**"（跑工具 / 写正文），而不是干等 —— 角色换成"原地小跑"那套，
#: 比一直托下巴更像在忙（2026-10-12）。它只在思考状态里有意义。
DSH_WORKING_SCENES = frozenset({"tool", "toolRemaining", "toolResult", "toolFailed", "writing"})
#: 终态在气泡栈里挂多久（毫秒）。对齐 dsh-pet 的 celebrateMs / failureMs（2400ms）：
#: 那个会话自己的状态机到点 settled、气泡文案消失，于是它从多会话列表里掉出去 ——
#: 既不常驻积压，也不会像"一次性提示"那样把别的会话的状态顶掉。
DSH_TERMINAL_MS = 2400
#: 同时在气泡栈里的会话上限（对齐 dsh-pet 的 MAX_SESSION_BUBBLES）：超出丢最早活动的那个。
MAX_DSH_SESSIONS = 12

#: dsh 会话状态 → 球旁边的文案（键与宿主侧 lib/dsh-activity.js 的 DSH_SCENES 对应）。
#: 内容与节奏参考 @linxin666/dsh-pet 的状态气泡词库（MIT，同目录 README 已注明来源）：
#: 那边是"对话在跑，宠物旁边一直挂着一句话，每 4 秒换一句"，这里照搬同一套语气，
#: 只保留适合球（一行、不卖萌）的那些。
#: `{tool}` 会被宿主报来的工具名替换（没有就写"工具"）。
DSH_BUBBLE_POOLS: dict[str, tuple[str, ...]] = {
    "dsh.prepare": (
        "准备开始",
        "新一轮，出发～",
        "打起精神，开干！",
        "氧气充满，下潜开始～",
        "摆好小桌板，接单开工！",
        "大肥鱼就位，看我表现～",
        "甩甩鱼尾，热身完毕！",
        "收到新任务，立马启动～",
    ),
    "dsh.waiting": (
        "等待模型响应",
        "呼叫大脑中，请稍等",
        "信号发射中，等一个回音",
        "灵感正在路上～",
        "滴——等待连线中",
        "声呐已经发出，竖起鱼耳听回声",
        "正在敲大脑的门，咚咚咚～",
        "电波传送中，稍等几秒呀",
        "马上连上线，别走开哦～",
    ),
    "dsh.thinking": (
        "正在思考",
        "嗯……让我想一想",
        "脑内风暴进行中",
        "思绪咕噜咕噜冒泡",
        "让子弹再飞一会儿",
        "大脑转起来了",
        "托着下巴仔细推演中…",
        "把零散线索串成一条线～",
        "在深海记忆库里翻找灵感",
        "这个点有点意思，多琢磨两秒",
        "快想透啦，差临门一脚！",
        "一边转圈圈一边理清逻辑",
    ),
    "dsh.writing": (
        "整理回复中",
        "组织语言中～",
        "落笔成文，请稍候",
        "奋笔疾书中",
        "把答案装进信封里",
        "字斟句酌，挑最顺口的说法",
        "灵感涌出来啦，哗啦啦往外写",
        "排版润色一下，更好读～",
        "马上写完，正做最后收尾",
        "把重点都给你标清清楚楚",
    ),
    "dsh.tool": (
        "正在使用 {tool}",
        "使唤 {tool} 跑个腿",
        "{tool} 上线干活",
        "工具走起：{tool}",
        "派 {tool} 去前线侦察一下",
        "掏出小法宝 {tool} 来帮忙",
        "交给 {tool} 处理这一步～",
    ),
    #: 并发工具：还有别的工具在跑时用这条（{n} = 剩余个数）。对齐 dsh-pet 的
    #: TOOL_REMAINING_POOL —— 一次并行调起几个工具时，不该急着报"消化结果"。
    "dsh.toolRemaining": (
        "还有 {n} 个工具在跑",
        "{n} 个工具并行进行中",
        "后台还有 {n} 个工具",
        "另 {n} 个工具还没收工",
        "多线程全开！还剩 {n} 路在忙",
        "另外 {n} 个小帮手正在往回赶",
    ),
    "dsh.toolResult": (
        "处理工具结果",
        "看看带回了什么",
        "消化一下刚到的结果",
        "把线索拼接起来",
        "拆开刚寄回来的情报包裹～",
        "对照一下结果对不对得上",
        "嗯嗯，收获到关键信息啦",
        "把刚拿到的结果记在小本本上",
    ),
    "dsh.toolFailed": (
        "工具执行失败",
        "哎呀，工具掉链子了",
        "这个工具今天不太听话",
        "没跑通，再来一次",
        "小工具绊了一跤，马上调整姿势",
        "碰到点小阻力，换条路绕过去",
    ),
    "dsh.done": (
        "完成啦",
        "搞定收工～",
        "这一轮圆满完成",
        "稳了，满分交卷",
        "拿下！击掌～",
        "叮咚！答案新鲜出炉啦",
        "大功告成，甩甩鱼尾庆祝！",
        "妥妥办好，快去瞧瞧吧～",
    ),
    "dsh.failed": (
        "执行失败",
        "哎呀，中途卡住了",
        "出了点岔子，缓缓再来",
        "被小石头绊倒了",
        "这波没跑顺，休息一秒再战",
    ),
    "dsh.interrupted": (
        "执行意外中断",
        "哎呀，被意外打断了",
        "半路踩了急刹车",
        "任务中途停住了，随时可以续上",
    ),
    "dsh.maxTokens": (
        "达到输出上限",
        "话说到一半被截断了",
        "一口气说太满，缓缓",
        "写得太投入超字数啦，可以让我接着说",
    ),
    "dsh.blocked": (
        "等待继续",
        "在这里等你发令",
        "蹲一个继续的指令",
        "竖起鲸鱼耳，等你下一步确认～",
        "先停在这儿等你点头哦",
    ),
}

#: 工具语义人话词库（键不含 "dsh." 前缀，不影响 selftest 场景集对齐检查）
_TOOL_SEMANTIC_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    # (工具名关键词, 无目标短语, 带具体目标短语)
    (
        ("read", "view", "cat", "open", "outline", "inspect", "list"),
        ("潜进文件里翻线索 · {tool}", "戴上小眼镜读内容（{tool}）", "顺着 {tool} 一行行细看"),
        ("翻开 {target} 仔细瞧瞧（{tool}）", "潜进 {target} 里找线索 · {tool}", "正细读 {target} 的细节（{tool}）"),
    ),
    (
        ("edit", "write", "patch", "replace", "multi_replace", "create"),
        ("动笔修改代码啦 · {tool}", "给代码缝缝补补（{tool}）", "认真落笔写改动 · {tool}"),
        ("动笔修改 {target} 啦（{tool}）", "给 {target} 缝缝补补 · {tool}", "正往 {target} 写入新改动（{tool}）"),
    ),
    (
        ("bash", "pwsh", "powershell", "shell", "cmd", "run_command", "exec", "terminal"),
        ("敲终端跑一下验证 · {tool}", "派 {tool} 去实测看结果", "命令行开机！{tool} 干活中"),
        ("在终端跑 {target} 验证（{tool}）", "派 {tool} 执行 {target} 看结果", "实测 {target} 中 · {tool}"),
    ),
    (
        ("grep", "glob", "search", "find", "ripgrep", "query"),
        ("顺着线索全库搜一圈 · {tool}", "撒网捞资料中（{tool}）", "翻箱倒柜找目标 · {tool}"),
        ("顺着「{target}」搜一圈（{tool}）", "正在全库定位 {target} · {tool}", "撒网打捞 {target} 线索（{tool}）"),
    ),
    (
        ("web", "fetch", "browser", "http", "url", "curl"),
        ("游去网上捞点资料 · {tool}", "顺着网页探探路（{tool}）", "在线翻阅资料中 · {tool}"),
        ("上网查 {target} 中（{tool}）", "顺着 {target} 捞资料 · {tool}", "在线翻阅 {target}（{tool}）"),
    ),
    (
        ("image", "draw", "paint", "screenshot", "vision", "ocr"),
        ("拿出小画笔认真创作 · {tool}", "调色构图进行中（{tool}）", "细细端详画面细节 · {tool}"),
        ("正在处理画面 {target}（{tool}）", "小画笔开工：{target} · {tool}", "细看 {target} 中（{tool}）"),
    ),
    (
        ("todo", "calendar", "caldav", "favorite", "hub", "note"),
        ("帮你翻翻小本本 · {tool}", "整理日程与清单中（{tool}）", "记事本翻页沙沙响 · {tool}"),
        ("整理 {target} 清单中（{tool}）", "翻看小本本：{target} · {tool}", "同步 {target} 进度（{tool}）"),
    ),
)

#: DSH 各场景对应的气泡状态指示圆点颜色
_DSH_SCENE_ACCENTS: dict[str, str] = {
    "prepare": "#66B2FF",
    "waiting": "#7D8CFF",
    "thinking": "#7D8CFF",
    "writing": "#58A8FF",
    "tool": "#36CBB8",
    "toolRemaining": "#36CBB8",
    "toolResult": "#4CC3FF",
    "toolFailed": "#FF9466",
    "done": "#2FD19B",
    "failed": "#FF7676",
    "interrupted": "#FF9466",
    "maxTokens": "#F5AE3B",
    "blocked": "#F5AE3B",
}


def _split_tool_detail(detail: str) -> tuple[str, str]:
    """把宿主传来的 `"Read · ball.py"` 拆成 `(工具名, 脱敏目标)`。"""
    raw = str(detail or "").strip()
    if " · " in raw:
        tool_name, target = raw.split(" · ", 1)
        return tool_name.strip() or "工具", target.strip()
    return raw or "工具", ""


def _pick_tool_line(detail: str, cursor: int) -> str | None:
    """按工具语义生成生动人话；不认识的工具类型返回 None，交由通用词库兜底。"""
    tool_name, target = _split_tool_detail(detail)
    lowered = tool_name.lower()
    for keywords, plain_pool, target_pool in _TOOL_SEMANTIC_RULES:
        if any(kw in lowered for kw in keywords):
            pool = target_pool if target else plain_pool
            tpl = pool[cursor % len(pool)]
            return tpl.replace("{tool}", tool_name).replace("{target}", target or tool_name)
    return None


def _compose_dynamic_dsh_line(
    scene: str,
    detail: str,
    voice: "BubbleVoice",
    state: dict,
    now: float,
    *,
    is_tick: bool = False,
) -> str:
    """为 DSH 运行中的会话生成自然生动的动态气泡文案（兼顾单测确定性与长任务陪伴感）。"""
    started_at = float(state.get("started_at") or now)
    scene_at = float(state.get("scene_at") or now)
    elapsed = max(0.0, now - started_at)
    stage_elapsed = max(0.0, now - scene_at)
    tool_count = int(state.get("tool_count") or 0)
    last_tool = str(state.get("last_tool") or "")
    had_error = bool(state.get("had_error"))
    ticks = int(state.get("ticks") or 0)

    # 1. 长任务终态战果总结（仅真实长耗时/多工具任务触发，不影响毫秒级单测）
    if scene == "done" and (elapsed >= 8.0 or tool_count >= 2):
        sec = max(1, int(round(elapsed)))
        if tool_count >= 2:
            return f"搞定收工！{sec} 秒连用 {tool_count} 个工具拿下～"
        return f"完成啦！专心忙了 {sec} 秒，快去看看～"

    # 2. 工具调用：带具体目标（如 Read · ball.py）、多工具推进或轮换时使用生动语义人话
    if scene == "tool" and detail:
        _tname, target = _split_tool_detail(detail)
        if target or is_tick or tool_count >= 2:
            semantic = _pick_tool_line(detail, ticks + tool_count)
            if semantic:
                return semantic

    # 3. 持续思考 / 写作 / 等待超过 12 秒：轮换时穿插真实时长、工具步数与衔接感
    if is_tick and scene in ("thinking", "writing", "waiting", "tool") and (elapsed >= 12.0 or stage_elapsed >= 10.0):
        sec = max(1, int(round(elapsed)))
        progress_lines: list[str] = []
        if had_error:
            progress_lines.append("刚绕过一个小坑，换个稳妥思路继续推进～")
        if last_tool and scene in ("thinking", "writing"):
            tname, target = _split_tool_detail(last_tool)
            ref = target or tname
            progress_lines.append(f"刚消化完 {ref} 的线索，正在整理方案")
        if elapsed >= 60.0:
            progress_lines.extend([
                f"大工程攻坚 {sec} 秒了，喝口水歇会儿，这边盯着呢～",
                f"已经全力推进 {sec} 秒（调了 {max(1, tool_count)} 次工具），绝不掉链子！",
            ])
        elif elapsed >= 28.0:
            progress_lines.extend([
                f"这题有点分量（已跑 {sec}s），大肥鱼稳稳啃着呢",
                f"持续输出中（已专注 {sec} 秒），马上拼出完整答案～",
            ])
        else:
            progress_lines.extend([
                f"已经专心忙了 {sec} 秒，快有眉目啦～",
                f"串联了 {max(1, tool_count)} 路线索，思路越来越清楚！",
            ])
        if progress_lines and (ticks % 2 == 1):
            return progress_lines[(ticks // 2) % len(progress_lines)]

    # 4. 常规场景：从扩充后的大肥鱼词库顺滑轮换
    raw = voice.pick(f"dsh.{scene}", force=True) or ""
    return raw.replace("{tool}", detail or "工具").replace("{n}", detail or "1")


class BubbleVoice:
    """气泡文案的轮换 + 节流（dsh-pet 的 round-robin 思路，时钟可注入便于测试）。

    · **同一场景**在 VOICE_ROTATE_MS 内重复触发 → 换下一句（而不是重复同一句），
      再快的连续触发也只当作一次"打扰"；
    · **不同场景之间不再设冷却**：一轮问答经常一秒内就结束了，旧规则里"任意两次
      提示至少隔 1.2 秒"会把紧接着的「回答好啦」直接吞掉 —— 用户看到的就是
      "任务进行中它一声不吭、答完了也不吭"。现在场景变了就允许冒。
    """

    def __init__(self, pools: dict[str, tuple[str, ...]] = BUBBLE_POOLS,
                 rotate_ms: int = VOICE_ROTATE_MS):
        self.pools = pools
        self.rotate_ms = rotate_ms
        self._cursor: dict[str, int] = {}
        self._last_scene = ""
        self._last_line = ""
        self._last_at = float("-inf")

    def pick(self, scene: str, now: float | None = None, *, force: bool = False) -> str | None:
        """挑一句该场景的话；同场景还在节流窗口内就返回 None。

        force=True 时不看节流 —— 给"场景已经翻篇"的调用方用（dsh 那边状态一变就要
        立刻换一句话，等 1.5 秒反而像卡住了）。
        """
        pool = self.pools.get(scene) or ()
        if not pool:
            return None
        now = time.monotonic() if now is None else now
        if not force and scene == self._last_scene and (now - self._last_at) * 1000.0 < self.rotate_ms:
            return None
        index = self._cursor.get(scene, 0) % len(pool)
        self._cursor[scene] = index + 1
        self._last_scene = scene
        self._last_line = pool[index]
        self._last_at = now
        return self._last_line


class BallBubble(QWidget):
    """球旁边的消息提示气泡：冒一行字、几秒后淡出，点一下也能立刻收。

    只做"提示"这一件事 —— 不抢焦点、不进任务栏、不影响球的拖动；
    样式与文案风格参考 dsh-pet 的状态气泡（球只需要提示，不要桌宠那套玩法）。
    """

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 提示是"顺嘴说一句"，不该把用户正在打字的窗口顶掉
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFont(styles.font(11))
        self._lines: list[str] = []
        self._collapsed = False
        self._more = 0
        #: 超过这个条数就折叠成「前 N 条 + (+M)」，鼠标悬停展开
        self._collapse_above = 1
        #: 悬停展开（peek）与点角标固定展开（pinned）—— 对齐 dsh-pet 的 stackPeek/stackPinned
        self._peek = False
        self._pinned = False
        #: 刚点角标收起过：这一次悬停不再自动展开（光标得先离开）
        self._suppress_hover = False
        #: 常驻气泡（dsh 任务状态）：点它打开面板之后不该消失
        self._persistent = False
        #: _relayout 算出来的几何：每条气泡的位置、是否折行、以及「+N」角标的位置
        self._rows: list[QRect] = []
        self._row_wrapped: list[bool] = []
        self._more_rect = QRect()
        self._anchor = QRect()
        self._tail_at_bottom = True
        #: 主气泡左侧的状态指示小圆点颜色（按场景变色，空串用品牌强调色）
        self._dot_color = ""
        #: 尾巴尖端在窗口里的 x（对准球心、必要时贴住主气泡的边）—— 不是主气泡中心：
        #: 球贴屏幕边时窗口会被挤回屏内，两者不再是同一个点，见 `_relayout`
        self._tail_x = 0
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.dismiss)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(220)
        self._fade.finished.connect(self._after_fade)

    # ------------------------------------------------------------------ 显示
    def show_stack(self, lines, anchor: QRect, duration_ms: int = BUBBLE_TTL_MS,
                   collapse_above: int = 1, accent: str = "") -> None:
        """在球旁边显示一叠提示。

        lines：全部条目，**第一条是主气泡**（多会话时由调用方按"最近活动"排好序），
        它钉在栈底紧贴球 —— 展开时其余气泡从它上方向上生长，主气泡与「+N」角标原地不动
        （dsh-pet 的 `.bubbleStack` column-reverse + `.bubbleAnchor` 就是这条规矩），
        所以指针不会因为换句重排而"脱离"气泡抖成 enter/leave 循环。

        duration_ms <= 0 表示**常驻**（不自动淡出）；dsh 任务进行中的状态就是这样挂着的。
        collapse_above：超过这么多条就折叠成「主气泡 + (+M)」，鼠标移上来展开全部，
        角标点一下可固定展开（再点收起）。
        """
        cleaned = [str(one or "").strip() for one in (lines or [])]
        cleaned = [one for one in cleaned if one]
        if not cleaned:
            return
        self._dot_color = str(accent or "")
        self._lines = cleaned
        self._collapse_above = max(1, int(collapse_above))
        self._more = max(0, len(cleaned) - self._collapse_above)
        self._sync_collapsed()
        self._persistent = duration_ms <= 0
        self._anchor = QRect(anchor)
        self._relayout()
        self._fade.stop()
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        self.update()
        # 先停掉上一轮的自动收起：这次若是常驻，旧定时器不该把新气泡收走
        self._hide_timer.stop()
        if duration_ms > 0:
            self._hide_timer.start(max(600, int(duration_ms)))

    def show_message(self, text: str, anchor: QRect, duration_ms: int = BUBBLE_TTL_MS,
                     accent: str = "") -> None:
        """显示单独一条提示（球自己的「等一个回音 / 回答好啦 / 互动台词」走这里）。"""
        self._dot_color = str(accent or "")
        self.show_stack([text], anchor, duration_ms, collapse_above=1)

    def _show_more(self) -> bool:
        """要不要画角标：条目多于折叠阈值就一直有（展开时它是「收起」按钮）。"""
        return len(self._lines) > self._collapse_above

    def _sync_collapsed(self) -> None:
        """按 peek / pinned 决定折叠与否（dsh-pet 的 `stackOpen = stackPeek || stackPinned`）。"""
        if len(self._lines) <= self._collapse_above:
            self._pinned = False            # 只剩一条，没什么可固定的了
        self._collapsed = (not (self._peek or self._pinned)
                           and len(self._lines) > self._collapse_above)

    def _visible_lines(self) -> list[str]:
        """折叠时只露前 N 条（dsh-pet 的折叠栈同理）。"""
        if self._collapsed:
            return self._lines[:self._collapse_above]
        return list(self._lines)

    def dismiss(self, immediate: bool = False) -> None:
        """收起气泡：默认淡出；immediate=True 立刻消失（球被隐藏时、测试里用）。"""
        self._hide_timer.stop()
        if not self.isVisible():
            return
        if immediate:
            self._fade.stop()
            self._after_fade()
            return
        self._fade.stop()
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _after_fade(self) -> None:
        self.hide()
        self.setWindowOpacity(1.0)

    @property
    def text(self) -> str:
        """当前第一条文案（折叠时就是露出来的那条）。"""
        return self._lines[0] if self._lines else ""

    @property
    def lines(self) -> list[str]:
        """全部条目（测试与调试用）。"""
        return list(self._lines)

    # ------------------------------------------------------------------ 排版
    def _relayout(self) -> None:
        """按"一条一个胶囊/卡片、垂直堆叠、超宽自动折行"算几何，绝不截断成省略号。"""
        metrics = QFontMetrics(self.font())
        shown = self._visible_lines()
        single_h = metrics.height() + BUBBLE_PAD_V * 2 + 4
        widths: list[int] = []
        heights: list[int] = []
        wrapped_flags: list[bool] = []
        for i, one in enumerate(shown):
            # 主气泡左侧给状态圆点多留 12px 呼吸宽度
            extra_w = BUBBLE_PAD_H * 2 + (24 if i == 0 else 14)
            max_text_w = max(80, BUBBLE_MAX_WIDTH - extra_w)
            adv = metrics.horizontalAdvance(one)
            if adv <= max_text_w:
                widths.append(int(adv + extra_w))
                heights.append(int(single_h))
                wrapped_flags.append(False)
            else:
                bound = metrics.boundingRect(
                    QRect(0, 0, int(max_text_w), 800),
                    int(Qt.TextWordWrap),
                    one,
                )
                widths.append(int(min(BUBBLE_MAX_WIDTH, bound.width() + extra_w + 4)))
                heights.append(int(max(single_h, bound.height() + BUBBLE_PAD_V * 2 + 6)))
                wrapped_flags.append(True)
        self._row_wrapped = wrapped_flags

        more_w = 0
        if self._show_more():
            more_w = max(BUBBLE_MORE_WIDTH,
                         metrics.horizontalAdvance(f"+{self._more}") + BUBBLE_MORE_PAD * 2)
        # 窗口宽度固定（最宽气泡 + 两侧角标位），**不随文案/条数变**：换句重画时主气泡
        # 与角标在屏幕上原地不动，指针就不会因为气泡缩放而"离开"。
        width = int(max(24, BUBBLE_MAX_WIDTH + 2 * (BUBBLE_MORE_GAP + BUBBLE_MORE_WIDTH)))
        primary_h = heights[0] if heights else single_h
        overhang = (max(16, min(single_h, primary_h) - 10) // 2) if more_w else 0
        height = (sum(heights) + BUBBLE_ROW_GAP * max(0, len(shown) - 1)
                  + BUBBLE_TAIL + overhang)

        self.resize(width, height)
        avail = screen_available_rect(self._anchor.center())
        top = self._anchor.top() - height - BUBBLE_GAP          # 默认贴在球上方
        self._tail_at_bottom = True
        if top < avail.top() + 6:                                # 上方放不下 → 挪到球下方
            top = self._anchor.bottom() + BUBBLE_GAP
            self._tail_at_bottom = False
        anchor_cx = self._anchor.center().x()
        left = anchor_cx - width // 2
        left = min(max(left, avail.left() + 6), avail.right() - width - 6)
        top = min(max(top, avail.top() + 6), avail.bottom() - height - 6)
        self.move(int(left), int(top))

        # 索引 0（主气泡）永远贴在最靠近球的那一侧，其余依次向外生长：展开时主气泡不动
        self._rows = []
        primary_w = int(widths[0])
        center = min(max(anchor_cx - int(left), primary_w // 2),
                     width - primary_w + primary_w // 2)
        if self._tail_at_bottom:
            cursor_y = height - BUBBLE_TAIL
            for row_w, row_h in zip(widths, heights):
                y = cursor_y - row_h
                row_x = min(max(center - int(row_w) // 2, 0), width - int(row_w))
                self._rows.append(QRect(int(row_x), int(y), int(row_w), int(row_h)))
                cursor_y = y - BUBBLE_ROW_GAP
        else:
            cursor_y = BUBBLE_TAIL
            for row_w, row_h in zip(widths, heights):
                y = cursor_y
                row_x = min(max(center - int(row_w) // 2, 0), width - int(row_w))
                self._rows.append(QRect(int(row_x), int(y), int(row_w), int(row_h)))
                cursor_y = y + row_h + BUBBLE_ROW_GAP
        # 尾巴尖端对准球心，但必须落在主气泡身上
        edge = self._rows[0]
        self._tail_x = min(max(anchor_cx - int(left), edge.left() + BUBBLE_TAIL + 2),
                           edge.right() - BUBBLE_TAIL - 2)
        self._more_rect = QRect()
        if more_w:
            more_h = max(16, min(single_h, primary_h) - 10)
            primary = self._rows[0]
            x = primary.right() + BUBBLE_MORE_GAP
            if x + more_w > width:
                x = primary.left() - BUBBLE_MORE_GAP - more_w
            y = primary.top() - more_h // 2 if self._tail_at_bottom else primary.bottom() - more_h // 2
            x = min(max(int(x), 0), width - int(more_w) - 1)
            y = max(0, min(int(y), height - int(more_h) - 1))
            self._more_rect = QRect(int(x), int(y), int(more_w), int(more_h))

    def follow(self, anchor: QRect) -> None:
        """球被拖动时，让气泡**实时**贴回球旁边（而不是等下一句刷新才跳过去）。

        只重算锚点并重排：尾巴朝向（球贴顶边时会翻到下方）、贴屏幕边时的水平夹取、
        跨屏时的可用区判断都跟 `show_stack` 走同一套 `_relayout`，所以拖动过程中
        气泡不会出现"半截在屏幕外"或"尾巴指空"的中间态。

        展开/固定展开的状态、当前文案、自动收起的剩余时间都不受影响 ——
        用户拖完球，气泡还挂在那儿，只是换了位置。
        """
        if not self.isVisible():
            return
        self._anchor = QRect(anchor)
        self._relayout()
        self.raise_()          # 重叠时压在球上面（否则拖动中可能被球 window 遮住一截）
        self.update()

    # ------------------------------------------------------------------ 交互
    def enterEvent(self, event):  # noqa: N802
        """鼠标移上来 → 展开整叠（dsh-pet 的 peek 也是悬停展开）。

        例外：用户刚点过角标把栈收起来 —— 这次悬停就不要再弹开，否则鼠标还停在
        原地、窗口又在光标底下，"收起"会被 enterEvent 立刻撤销，看起来就是点了没反应。
        """
        if not self._suppress_hover:
            self._peek = True
            if self._collapsed:
                self._sync_collapsed()
                self._relayout()
                self.update()
        super().enterEvent(event)

    def _pointer_over(self) -> bool:
        """光标此刻是否还落在气泡窗口上。

        用来识别**假 Leave**：换句会让窗口重新缩放，Qt 有时会补发一次 LeaveEvent，
        而光标其实没动 —— 那种情况不该把展开的栈折回去（否则会和 enter 抖成循环）。
        """
        from PySide6.QtGui import QCursor

        try:
            return self.isVisible() and self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        except RuntimeError:          # 窗口已经销毁
            return False

    def leaveEvent(self, event):  # noqa: N802
        """移开 → 折回「主气泡 + (+N)」（点住角标固定展开时除外）。

        真的移开也意味着"这次悬停收起的约定"结束：下次移回来照常展开。
        """
        if not self._pointer_over():
            self._suppress_hover = False
            self._peek = False
            was = self._collapsed
            self._sync_collapsed()
            if self._collapsed != was:
                self._relayout()
                self.update()
        super().leaveEvent(event)

    # ------------------------------------------------------------------ 绘制
    def mousePressEvent(self, event):  # noqa: N802
        point = event.position().toPoint()
        if not self._more_rect.isNull() and self._more_rect.contains(point):
            if self._collapsed:
                # 收起状态点角标 → 固定展开（dsh-pet 的 stackPinned，触屏也点得动）
                self._pinned = True
                self._peek = True
                self._suppress_hover = False
            else:
                # 展开状态点角标 → **收起**，并且这次悬停别再自动弹开。
                # （旧实现只是把 peek 换成 pinned，视觉上完全没变化 —— 鼠标不移开就
                # 永远没有"关掉"的路径，用户看到的就是"点 × 没反应"。）
                self._pinned = False
                self._peek = False
                self._suppress_hover = True
            self._sync_collapsed()
            self._relayout()
            self.update()
            event.accept()
            return
        self.clicked.emit()
        if not self._persistent:        # 一次性提示点一下就收；常驻的（dsh 状态）留着
            self.dismiss()
        event.accept()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rows = self._rows
        if not rows:
            painter.end()
            return
        is_light = styles.is_light()
        surface_hex = styles.PAL.get("SURFACE_2", "#20242f")
        border_hex = styles.PAL.get("BORDER", "#2b3140")
        text_color = styles.PAL.get("TEXT", "#e9ecf4")
        brand = self._dot_color or styles.BRAND.get("chat", styles.ACCENT)
        bg_color = QColor(styles.mix(surface_hex, "#ffffff", 0.35) if is_light
                          else styles.mix(surface_hex, "#141a2b", 0.25))
        bg_color.setAlpha(244 if is_light else 236)
        soft_border = QColor(styles.mix(border_hex, brand, 0.42 if is_light else 0.48))
        soft_border.setAlpha(215)

        # 尾巴：对准球心（球贴屏幕边、气泡被挤到一侧时它与主气泡中心不是一回事）
        edge = rows[0]
        cx = self._tail_x
        if self._tail_at_bottom:
            base = edge.bottom() - 1.2
            points = QPolygonF([QPointF(cx - 6.5, base), QPointF(cx + 6.5, base),
                                QPointF(cx, base + BUBBLE_TAIL)])
        else:
            base = edge.top() + 1.2
            points = QPolygonF([QPointF(cx - 6.5, base), QPointF(cx + 6.5, base),
                                QPointF(cx, base - BUBBLE_TAIL)])

        painter.setFont(self.font())
        metrics = QFontMetrics(self.font())
        shown = self._visible_lines()
        for index, rect in enumerate(rows):
            body = QRectF(rect).adjusted(0.6, 0.6, -0.6, -0.6)
            radius = min(14.0, body.height() / 2.0)
            # 轻柔毛玻璃底 + 状态淡色描边
            painter.setPen(QPen(soft_border, 1.15))
            painter.setBrush(bg_color)
            painter.drawRoundedRect(body, radius, radius)
            # 顶部极细高光线，增强通透卡片层次感
            hi_c = QColor(255, 255, 255, 130 if is_light else 28)
            painter.setPen(QPen(hi_c, 0.9))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(body.adjusted(1.0, 1.0, -1.0, -1.0),
                                    max(2.0, radius - 1.0), max(2.0, radius - 1.0))
            if index == 0:
                # 尾巴与主气泡自然融合，并带两侧细描边
                painter.setPen(Qt.NoPen)
                painter.setBrush(bg_color)
                painter.drawPolygon(points)
                painter.setPen(QPen(soft_border, 1.1))
                painter.drawLine(points[0], points[2])
                painter.drawLine(points[1], points[2])
                # 左侧状态指示小圆点 + 柔光外晕（多行时对齐第一行中心）
                is_wrapped = index < len(self._row_wrapped) and self._row_wrapped[index]
                dot_x = body.left() + BUBBLE_PAD_H + 3.2
                dot_y = (body.top() + BUBBLE_PAD_V + metrics.height() / 2.0 + 1.5) if is_wrapped else body.center().y()
                dot_halo = QColor(brand)
                dot_halo.setAlpha(68)
                painter.setPen(Qt.NoPen)
                painter.setBrush(dot_halo)
                painter.drawEllipse(QPointF(dot_x, dot_y), 5.0, 5.0)
                painter.setBrush(QColor(brand))
                painter.drawEllipse(QPointF(dot_x, dot_y), 2.7, 2.7)
            painter.setPen(QColor(text_color))
            left_pad = BUBBLE_PAD_H + (12 if index == 0 else 0)
            inner = body.adjusted(left_pad, BUBBLE_PAD_V, -BUBBLE_PAD_H, -BUBBLE_PAD_V)
            label = shown[index] if index < len(shown) else ""
            is_wrapped = index < len(self._row_wrapped) and self._row_wrapped[index]
            flags = int(Qt.TextWordWrap | Qt.AlignVCenter | (Qt.AlignLeft if is_wrapped else Qt.AlignHCenter))
            painter.drawText(inner, flags, label)

        # 角标：折叠时显示「+N」（还有几条），展开时变成「×」（点一下收起）
        if not self._more_rect.isNull():
            more = QRectF(self._more_rect)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(styles.ACCENT))
            painter.drawRoundedRect(more, more.height() / 2, more.height() / 2)
            painter.setPen(QColor("#ffffff"))
            label = f"+{self._more}" if self._collapsed else "×"
            painter.drawText(more, int(Qt.AlignCenter), label)
        painter.end()


#: 悬停迷你互动胶囊：悬停在球上稍作停留即淡出，提供一键摸头/戳脸/喂鱼干/抽小签。
#: 纯矢量绘制、双主题自适应毛玻璃质感、带指向悬浮球的小尖角，面板展开/收起成竖条/拖动时自动隐藏。
ACTION_DOCK_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("pet", "#FF75AE", "摸摸头（也可直接滑过头顶）"),
    ("poke", "#FF9466", "戳戳脸（也可鼠标中键）"),
    ("snack", "#F5AE3B", "投喂小鱼干（也可向上滚轮）"),
    ("fortune", "#55AEFF", "抽一句大肥鱼小签"),
)
ACTION_DOCK_BTN = 26
ACTION_DOCK_GAP = 6
ACTION_DOCK_PAD_H = 8
ACTION_DOCK_PAD_V = 5
ACTION_DOCK_TIP = 5


class BallActionDock(QWidget):
    """球下方的迷你快捷互动胶囊：4 个带柔彩圆底托的萌系矢量圆钮，点一下立刻逗大肥鱼玩。"""

    action_triggered = Signal(str)
    hovered_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self._hover_idx = -1
        self._pressed_idx = -1
        self._hovered = False
        self._tip_on_top = True
        self._btn_rects: list[QRectF] = []
        n = len(ACTION_DOCK_ITEMS)
        width = ACTION_DOCK_PAD_H * 2 + n * ACTION_DOCK_BTN + max(0, n - 1) * ACTION_DOCK_GAP
        height = ACTION_DOCK_PAD_V * 2 + ACTION_DOCK_BTN + ACTION_DOCK_TIP
        self.setFixedSize(width, height)
        self._rebuild_rects()
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(150)
        self._fade.finished.connect(self._on_fade_finished)
        self._hiding = False

    def _rebuild_rects(self) -> None:
        y0 = (ACTION_DOCK_TIP if self._tip_on_top else 0) + ACTION_DOCK_PAD_V
        self._btn_rects = [
            QRectF(ACTION_DOCK_PAD_H + i * (ACTION_DOCK_BTN + ACTION_DOCK_GAP),
                   y0, ACTION_DOCK_BTN, ACTION_DOCK_BTN)
            for i in range(len(ACTION_DOCK_ITEMS))
        ]

    def show_near(self, anchor: QRect) -> None:
        """定位到球正下方（底边放不下时翻到球正上方），轻柔淡入。"""
        avail = screen_available_rect(anchor.center())
        w, h = self.width(), self.height()
        left = anchor.center().x() - w // 2
        left = min(max(left, avail.left() + 6), avail.right() - w - 6)
        top = anchor.bottom() + 1
        self._tip_on_top = True
        if top + h > avail.bottom() - 6:
            top = anchor.top() - h - 1
            self._tip_on_top = False
        self._rebuild_rects()
        top = min(max(top, avail.top() + 6), avail.bottom() - h - 6)
        self.move(int(left), int(top))
        self._hiding = False
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
        self.raise_()
        self._fade.stop()
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(1.0)
        self._fade.start()
        self.update()

    def hide_soft(self) -> None:
        if not self.isVisible() or self._hiding:
            return
        self._hiding = True
        self._fade.stop()
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def hide_now(self) -> None:
        self._fade.stop()
        self._hiding = False
        self._hovered = False
        self._hover_idx = -1
        self._pressed_idx = -1
        if self.isVisible():
            self.hide()
        self.setWindowOpacity(1.0)

    def _on_fade_finished(self) -> None:
        if self._hiding:
            self._hiding = False
            self.hide()
            self.setWindowOpacity(1.0)

    @property
    def is_hovered(self) -> bool:
        return self._hovered

    def _hit_index(self, pos: QPointF) -> int:
        for i, rect in enumerate(self._btn_rects):
            if rect.adjusted(-2, -2, 2, 2).contains(pos):
                return i
        return -1

    def enterEvent(self, event):  # noqa: N802
        self._hovered = True
        self.hovered_changed.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hovered = False
        self._hover_idx = -1
        self._pressed_idx = -1
        self.hovered_changed.emit(False)
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        idx = self._hit_index(event.position())
        if idx != self._hover_idx:
            self._hover_idx = idx
            if 0 <= idx < len(ACTION_DOCK_ITEMS):
                self.setToolTip(ACTION_DOCK_ITEMS[idx][2])
            else:
                self.setToolTip("")
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            idx = self._hit_index(event.position())
            self._pressed_idx = idx
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            idx = self._hit_index(event.position())
            pressed = self._pressed_idx
            self._pressed_idx = -1
            self.update()
            if idx >= 0 and idx == pressed:
                self.action_triggered.emit(ACTION_DOCK_ITEMS[idx][0])
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @staticmethod
    def _paint_icon(painter: QPainter, kind: str, center: QPointF, color: QColor) -> None:
        cx, cy = center.x(), center.y()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if kind == "pet":
            # 胖乎乎手绘爱心
            path = QPainterPath()
            s = 5.4
            path.moveTo(cx, cy + s * 0.85)
            path.cubicTo(cx - s * 1.35, cy + s * 0.05, cx - s * 1.15, cy - s * 1.05, cx, cy - s * 0.30)
            path.cubicTo(cx + s * 1.15, cy - s * 1.05, cx + s * 1.35, cy + s * 0.05, cx, cy + s * 0.85)
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPath(path)
        elif kind == "poke":
            # 萌系戳戳小波纹 + 中心圆点
            painter.setPen(QPen(color, 1.45))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), 5.3, 5.3)
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(cx, cy), 2.2, 2.2)
        elif kind == "snack":
            # 迷你小鱼干轮廓（圆润鱼身 + 燕尾 + 小眼）
            body = QPainterPath()
            body.addEllipse(QRectF(cx - 5.4, cy - 3.3, 8.2, 6.6))
            tail = QPolygonF([
                QPointF(cx + 2.0, cy),
                QPointF(cx + 6.0, cy - 3.3),
                QPointF(cx + 6.0, cy + 3.3),
            ])
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPath(body)
            painter.drawPolygon(tail)
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(QPointF(cx - 2.6, cy - 0.7), 1.0, 1.0)
        else:
            # 四角幸运闪星
            star = QPainterPath()
            r_out, r_in = 5.8, 2.0
            for k in range(8):
                ang = k * math.pi / 4.0 - math.pi / 2.0
                r = r_out if k % 2 == 0 else r_in
                px, py = cx + math.cos(ang) * r, cy + math.sin(ang) * r
                if k == 0:
                    star.moveTo(px, py)
                else:
                    star.lineTo(px, py)
            star.closeSubpath()
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPath(star)
        painter.restore()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        is_light = styles.is_light()
        brand = styles.BRAND.get("chat", styles.ACCENT)
        if is_light:
            bg = QColor("#f7faff")
            bg.setAlpha(242)
            border = QColor(styles.mix("#cbd8ee", brand, 0.34))
            border.setAlpha(220)
            inner_hi = QColor(255, 255, 255, 195)
        else:
            bg = QColor("#1b2233")
            bg.setAlpha(234)
            border = QColor(styles.mix("#33415c", brand, 0.42))
            border.setAlpha(215)
            inner_hi = QColor(255, 255, 255, 30)

        top_y = float(ACTION_DOCK_TIP) if self._tip_on_top else 0.8
        body_h = float(self.height() - ACTION_DOCK_TIP) - 0.8
        pill = QRectF(0.8, top_y, self.width() - 1.6, body_h)
        radius = pill.height() / 2.0

        # 胶囊底板 + 细高光内框
        painter.setPen(QPen(border, 1.15))
        painter.setBrush(bg)
        painter.drawRoundedRect(pill, radius, radius)
        painter.setPen(QPen(inner_hi, 0.9))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(pill.adjusted(1.0, 1.0, -1.0, -1.0),
                                max(2.0, radius - 1.0), max(2.0, radius - 1.0))

        # 指向悬浮球的精致小尖角
        cx = pill.center().x()
        if self._tip_on_top:
            base_y = pill.top() + 0.8
            tip = QPolygonF([QPointF(cx - 5.2, base_y), QPointF(cx + 5.2, base_y),
                             QPointF(cx, 0.8)])
        else:
            base_y = pill.bottom() - 0.8
            tip = QPolygonF([QPointF(cx - 5.2, base_y), QPointF(cx + 5.2, base_y),
                             QPointF(cx, self.height() - 0.8)])
        painter.setPen(Qt.NoPen)
        painter.setBrush(bg)
        painter.drawPolygon(tip)
        painter.setPen(QPen(border, 1.1))
        painter.drawLine(tip[0], tip[2])
        painter.drawLine(tip[1], tip[2])

        # 4 个带柔和糖果色圆底托的萌系圆钮（悬停轻浮 + 柔光外圈）
        for i, (kind, hex_color, _tip_text) in enumerate(ACTION_DOCK_ITEMS):
            rect = QRectF(self._btn_rects[i])
            base_color = QColor(hex_color)
            hovered = i == self._hover_idx
            pressed = i == self._pressed_idx
            if hovered and not pressed:
                rect = rect.translated(0.0, -1.2)
            elif pressed:
                rect = rect.translated(0.0, 0.4)

            # 常态就有极柔的彩色糖果底托，悬停/按下高亮增强
            fill = QColor(base_color)
            if pressed:
                fill.setAlpha(90 if is_light else 95)
            elif hovered:
                fill.setAlpha(56 if is_light else 68)
            else:
                fill.setAlpha(24 if is_light else 32)
            painter.setBrush(fill)
            if hovered or pressed:
                ring = QColor(base_color)
                ring.setAlpha(185)
                painter.setPen(QPen(ring, 1.25))
            else:
                ring = QColor(base_color)
                ring.setAlpha(55 if is_light else 70)
                painter.setPen(QPen(ring, 0.9))
            painter.drawEllipse(rect.adjusted(0.6, 0.6, -0.6, -0.6))
            self._paint_icon(painter, kind, rect.center(), base_color)
        painter.end()


class BallWidget(QWidget):
    """屏幕边上的小圆球：单击展开/收起面板，按住拖动移动位置，支持摸头/戳脸/投喂/深睡互动。"""

    clicked = Signal()
    dragged = Signal(int, int)     # 拖动过程中（实时）
    dropped = Signal(int, int)     # 松手（用于记住位置）
    menu_requested = Signal(QPoint)
    interacted = Signal(str)       # 互动事件：pet / poke / snack / drag / land / wake
    hover_changed = Signal(bool)   # 悬停状态变化（供迷你互动条联动）
    #: 靠边收起的形态意图变化：True = 球（含正在展开）、False = 收成条（含正在收起）。
    #: 气泡据此闭嘴 —— 收起成条时球不在画面上，条旁边不该再冒字（2026-12-09 用户要求）。
    dock_formed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # 球自己不抢焦点：点它只是展开面板，不应该把用户正在打字的窗口顶掉
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self._ball_size = BALL_SIZE
        self._style_preset = "crystal"
        self._color_preset = "auto"
        self._ball_opacity = 1.0
        self._particles_enabled = True
        self.setFixedSize(self._ball_size, self._ball_size)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("单击对话 · 滑头摸摸 · 中键戳脸 · 滚轮喂鱼干 · 拖动拎起 · 右键更多")
        self._press_pos: QPoint | None = None
        self._press_origin: QPoint | None = None
        self._dragging = False
        self._pressed = False
        self._hover = False
        #: 悬停动画进度（0=静止，1=完全悬停）与摇摆相位
        self._hover_t = 0.0
        self._hover_clock = 0.0
        #: 悬停反应：进度动画（放大/回落的缓动）+ 摇摆节拍（只在悬停时跑）
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(BALL_HOVER_MS)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_progress)
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(BALL_HOVER_TICK_MS)
        self._hover_timer.timeout.connect(self._tick_hover)
        #: 角色状态（闲置打瞌睡 / 思考）与它的节拍时钟（秒）
        self._mood = MOOD_IDLE
        self._role_clock = 0.0
        #: 最近一次活跃交互或状态变化的时刻：长时间静置自动切入深度熟睡（sleep）
        self._last_interact_clock = 0.0
        #: "正在跑工具 / 写东西"（不只是干等）：思考状态下换成"原地小跑"那套
        self._working = False
        #: 进入当前状态（或换了动作池）的时刻：动作池按它轮换，避免一直重复同一个动作
        self._avatar_since = 0.0
        #: 一次性情绪动作（完成欢呼 / 失败垂头 / 摸头 / 戳脸 / 投喂）与它的到期时刻
        self._emotion_key = ""
        self._emotion_until = 0.0
        #: 生动物理微动：果冻弹性、拖拽惯性倾摆、光标视线微跟随、轻量矢量粒子
        self._squash_age = 99.0
        self._squash_amp = 0.0
        #: 从小组件拎出来时的「透明气泡充气」动效计时（秒）与拖入小组件时的「气泡褪去预览」
        self._bubble_pop_age = 99.0
        self._dock_preview = False
        self._tilt_deg = 0.0
        self._tilt_target = 0.0
        self._look_x = 0.0
        self._look_y = 0.0
        self._look_target_x = 0.0
        self._look_target_y = 0.0
        self._particles: list[dict] = []
        self._particle_seed = 0
        #: 滑头摸头识别器（仅监测头顶上半区的水平往复滑动）
        self._pat_last_x: float | None = None
        self._pat_last_dir = 0
        self._pat_reversals = 0
        self._pat_travel = 0.0
        self._pat_window_start = 0.0
        self._pat_cooldown_until = 0.0
        #: 拖拽过程统计（计算速度倾摆与防刷屏气泡）
        self._last_drag_x = 0
        self._drag_distance = 0
        self._drag_announced = False
        self._drag_bubble_cooldown = 0.0
        self._wheel_cooldown_until = 0.0
        self._role_timer = QTimer(self)
        self._role_timer.setInterval(BALL_ROLE_TICK_MS)
        self._role_timer.timeout.connect(self._tick_role)
        #: 头像动图（没有素材时为 None，那就回退到自绘圆 + 「鱼」字）
        self._movie: QMovie | None = None
        #: 三套状态动图与各自的取景（素材尺寸可能各不相同，所以取景**按套**存）
        self._movies: dict[str, QMovie] = {}
        self._avatar_sources: dict[str, QRect] = {}
        self._avatar_key = ""
        #: 从素材里取「头肩」那块方形区域（素材多是全身竖构图）
        self._avatar_source = QRect()
        self._load_avatar()
        #: 可见性自愈（见模块顶部 BALL_HEAL_* 注释）：定时自检 + 异常时重建窗口。
        #: 定时器只在球可见时跑（showEvent 启动、hideEvent 停）。
        self._heal_timer = QTimer(self)
        self._heal_timer.setInterval(BALL_HEAL_TICK_MS)
        self._heal_timer.timeout.connect(self._heal_tick)
        self._heal_recheck = QTimer(self)
        self._heal_recheck.setSingleShot(True)
        self._heal_recheck.timeout.connect(self._heal_recheck_surface)
        #: 上一次重建的时刻 / 连续重建次数 / 暂停自愈到什么时候（都是 monotonic 秒）
        self._last_heal_rebuild = 0.0
        self._heal_rebuilds = 0
        self._heal_misses = 0
        self._heal_paused_until = 0.0
        #: 屏幕信号是否已接上 / 已接上的屏幕（id 集合）。showEvent 会反复调用，
        #: 不能每次都 disconnect/connect（PySide6 未连接时 disconnect 只发 RuntimeWarning）。
        self._signals_bound = False
        self._bound_screen_ids: set[int] = set()
        #: ---- 靠边收起（见模块顶部 DOCK_* 说明）----
        #: 吸附在哪一边（"" = 没吸附，就是普通的整球窗口；"left" / "right"）
        self._dock_side = ""
        #: 吸附时的可用区：展开/收起动画按它重算 x（换屏、改分辨率时重新锚一次）
        self._dock_avail = QRect()
        #: 吸附时的纵向中心（展开/收起都按它居中，所以形态变化时不会上下跑）
        self._dock_cy = 0
        #: 内部移动窗口（吸附动画 / 重建 native 窗口）时置位：
        #: 这期间的位置变化不算"被外部挪走"，不能把吸附状态清掉
        self._dock_moving = False
        #: 面板是不是开着：开着时鼠标移开也不收起（用户正盯着面板看内容）
        self._panel_open = False
        #: 外部附属控件（迷你互动条）是不是被悬停：悬停互动条时不要把靠边球收回去
        self._external_hover = False
        #: 条 ↔ 球 的过渡进度：0 = 条（收起）、1 = 球（展开）。非吸附状态恒为 1。
        self._dock_progress = 1.0
        #: 目标形态（0/1）：轮询与点击据此判断"要不要开始一次切换"
        self._dock_target = 1.0
        #: 形态意图（True = 球 / False = 条）：`dock_formed` 只在它翻转时发一次信号，
        #: 气泡按它判断"球还在不在画面上"，不必等动画真的走到位。
        self._dock_formed = True
        self._dock_anim = QVariantAnimation(self)
        self._dock_anim.setDuration(DOCK_ANIM_MS)
        self._dock_anim.setEasingCurve(QEasingCurve.InOutCubic)
        self._dock_anim.valueChanged.connect(self._on_dock_progress)
        #: 吸附期间的低频轮询：**透明像素不会产生 enterEvent**，而球的卡通头像有一大片
        #: 透明区 —— 只靠事件的话，鼠标停在收起态的透明处不会展开（用户会以为坏了）。
        #: 而且窗口尺寸每帧在变，Windows 报的 leave/enter 不可靠：形态切换只由它决定。
        self._dock_watch = QTimer(self)
        self._dock_watch.setInterval(DOCK_WATCH_MS)
        self._dock_watch.timeout.connect(self._on_dock_watch)

    # ------------------------------------------------------------------ 外观
    def apply_theme(self) -> None:
        self.update()

    @property
    def ball_size(self) -> int:
        return self._ball_size

    def set_appearance(
        self,
        *,
        style: str | None = None,
        size: int | None = None,
        color: str | None = None,
        opacity: int | float | None = None,
        particles_enabled: bool | None = None,
    ) -> None:
        """实时更新悬浮球外观（样式预设 / 直径 / 配色 / 透明度 / 互动粒子），保持球心不动。"""
        if style is not None:
            valid_styles = {k for k, _n, _d in BALL_STYLE_CHOICES}
            self._style_preset = style if style in valid_styles else "crystal"
        if color is not None:
            raw_c = str(color or "auto").strip()
            if raw_c == "auto" or raw_c in BALL_COLOR_HEX or (
                raw_c.startswith("#") and len(raw_c) in (4, 7) and QColor(raw_c).isValid()
            ):
                self._color_preset = raw_c
            else:
                self._color_preset = "auto"
        if opacity is not None:
            try:
                val = float(opacity)
                if val > 1.0:
                    val /= 100.0
                self._ball_opacity = max(BALL_OPACITY_MIN / 100.0, min(1.0, val))
            except Exception:
                self._ball_opacity = 1.0
        if particles_enabled is not None:
            self._particles_enabled = bool(particles_enabled)
            if not self._particles_enabled:
                self._particles.clear()
        if size is not None:
            try:
                wanted = max(BALL_SIZE_MIN, min(BALL_SIZE_MAX, int(round(float(size)))))
            except Exception:
                wanted = BALL_SIZE
            if wanted != self._ball_size:
                old_geo = self.expanded_geometry()
                center = old_geo.center()
                self._ball_size = wanted
                if self._dock_side:
                    self._reanchor_dock()
                else:
                    self._dock_moving = True
                    try:
                        self.setFixedSize(self._ball_size, self._ball_size)
                        target = QRect(
                            center.x() - self._ball_size // 2,
                            center.y() - self._ball_size // 2,
                            self._ball_size,
                            self._ball_size,
                        )
                        super().move(clamp_rect(target, center))
                    finally:
                        self._dock_moving = False
        self.update()

    # ------------------------------------------------------------------ 头像
    def _load_avatar(self) -> None:
        """加载各状态动图；优先真彩透明 WebP，缺失时自动回退同名 GIF 或兜底素材，全缺才退回自绘圆。

        状态切换时只换**当前播放的动图**（见 `_sync_avatar`），所以小人真的会
        "跟着状态换动作"：闲置眨眼打瞌睡、思考时手托下巴、悬停时挥手。
        """
        for key, filename in AVATAR_STATE_FILES.items():
            primary = ASSETS_DIR / filename
            loaded = self._make_movie(primary, key)
            if loaded is None and primary.suffix.lower() == ".webp":
                legacy = primary.with_suffix(".gif")
                if legacy.exists():
                    loaded = self._make_movie(legacy, key)
            if loaded is not None:
                movie, source = loaded
                self._movies[key] = movie
                self._avatar_sources[key] = source
        if not self._movies:
            for fallback_name in (AVATAR_FILE, AVATAR_FALLBACK_GIF):
                loaded = self._make_movie(ASSETS_DIR / fallback_name, MOOD_IDLE)
                if loaded is not None:
                    movie, source = loaded
                    self._movies[MOOD_IDLE] = movie
                    self._avatar_sources[MOOD_IDLE] = source
                    logger.info("状态动图都不在，退回兜底素材 %s（动作等同 idle）", fallback_name)
                    break
        if not self._movies:
            logger.info("球头像素材不在（%s），用自绘圆代替", ASSETS_DIR)
            return
        self._avatar_key = ""
        self._sync_avatar(force=True)

    def _make_movie(self, path: Path, key: str = "") -> tuple[QMovie, QRect] | None:
        """读一个动图 → (QMovie, 头肩取景)；文件不在或读不出来返回 None。

        两种素材形态都支持：
        · **竖构图全身图**（192×208，旧素材/兜底）：取上部约 62% 的高度做成方形
          （水平居中），绘制时再裁成圆形；
        · **方形头肩特写**（120×120，2026-11-11 起的大肥鱼素材，
          `tools/make_dafeiyu_avatars.py` 生成）：**直接取全图** —— 它本身就是裁好的
          头肩，再按 0.62 高度裁会把下巴/肩膀切掉。
        `key` 用来查 :data:`AVATAR_FRAME_TWEAKS`：个别动作（挥手的胳膊）本来就贴到
        画面边缘，通用取景会把伸出去的那截切掉，需要单独放宽/平移（只对非方形素材生效）。
        """
        if not path.exists():
            logger.info("状态动图不在：%s", path.name)
            return None
        movie = QMovie(str(path))
        if not movie.isValid():
            logger.warning("球头像动图读不出来：%s", path)
            return None
        size = QImageReader(str(path)).size()
        if size.isEmpty():
            movie.jumpToFrame(0)
            size = movie.frameRect().size()
        dx, dy, grow = AVATAR_FRAME_TWEAKS.get(key, (0, 0, 0))
        if size.width() == size.height():
            # 方形 = 已经是头肩特写：全图取景
            side = size.width()
            x = y = 0
        else:
            side = max(8, min(size.width(), int(size.height() * 0.62) + grow))
            x = max(0, min((size.width() - side) // 2 + dx, max(0, size.width() - side)))
            y = max(0, min(dy, max(0, size.height() - side)))
            side = max(8, min(side, size.width() - x, size.height() - y))
        source = QRect(int(x), int(y), int(side), int(side))
        movie.setCacheMode(QMovie.CacheAll)
        movie.frameChanged.connect(lambda _frame=0: self.update())
        # 换素材后想核对球径是否还"原始像素"：看这一行 —— 显示区 / 取样方形 = 1.00 就是 1:1
        shown = int(BALL_SIZE - 2 * BALL_INSET_REST)
        logger.info("球头像 %s：素材 %d×%d → 取景 %d×%d@(%d,%d)，静止显示区 %dpx（缩放 %.2f×）",
                    path.name, size.width(), size.height(), side, side, x, y, shown,
                    shown / side if side else 1.0)
        return movie, source

    def _pool_pick(self, state_key: str, period: float, pool: tuple[str, ...] | None = None) -> str:
        """在动作池里按"进入这个状态多久了"轮换：每 period 秒换下一项，循环。

        池里缺素材的项会被跳过；一个可用项都没有时退回手里的任意一套。
        """
        wanted = tuple(pool or AVATAR_POOLS.get(state_key) or (state_key,))
        keys = [key for key in wanted if key in self._movies]
        if not keys:
            keys = list(self._movies) or [state_key]
        if len(keys) == 1 or period <= 0:
            return keys[0]
        elapsed = max(0.0, self._role_clock - self._avatar_since)
        return keys[int(elapsed / period) % len(keys)]

    def _pick_avatar_key(self) -> str:
        """当前该播哪套动作：拖拽拎起 > 情绪/互动 > 悬停（挥手/蹦）> 在跑工具（小跑）> 久置深睡 > 闲置/思考池。

        "动作池"就是**同一个状态里也会有不同动作**：闲置是打瞌睡↔安静等着（久置自动进入深睡），
        思考是托下巴↔原地小跑，悬停是挥手↔蹦一下（详见 :data:`AVATAR_POOLS`）。
        """
        if self._dragging and "drag" in self._movies:
            return "drag"
        if (self._emotion_key and self._emotion_key in self._movies
                and self._role_clock < self._emotion_until):
            return self._emotion_key
        if self._hover and AVATAR_HAPPY in self._movies:
            return self._pool_pick(AVATAR_HAPPY, AVATAR_HAPPY_SWITCH_S)
        if self._working and "busy" in self._movies:
            return "busy"
        if (self._mood == MOOD_IDLE and "sleep" in self._movies
                and (self._role_clock - self._last_interact_clock) >= BALL_SLEEP_AFTER_S):
            return "sleep"
        return self._pool_pick(self._mood, AVATAR_SWITCH_S)

    def play_emotion(self, name: str, duration_ms: int = AVATAR_EMOTION_MS) -> bool:
        """演一次**情绪动作**（完成 → 蹦一下；失败/被打断 → 垂头丧气；摸头/戳脸/投喂），到点自动回落。

        情绪优先级最高（连悬停都让位：任务刚失败时用户最该看到的就是"它垂头丧气"）。
        返回是否真的排上了（素材不在时返回 False，调用方不必知情）。
        """
        key = AVATAR_EMOTION_ALIASES.get(str(name or ""), str(name or ""))
        if key not in self._movies:
            return False
        self._emotion_key = key
        self._emotion_until = self._role_clock + max(0.6, duration_ms / 1000.0)
        self._last_interact_clock = self._role_clock
        if key == "jump":
            self._trigger_bounce(0.055)
            self._spawn_particles("star", 5)
        elif key == "pet":
            self._trigger_bounce(0.038)
            self._spawn_particles("heart", 5)
        elif key == "poke":
            self._trigger_bounce(0.062)
            self._spawn_particles("ripple", 1)
            self._spawn_particles("bubble", 4)
        elif key == "snack":
            self._trigger_bounce(0.045)
            self._spawn_particles("flower", 4)
            self._spawn_particles("star", 3)
        self._sync_avatar(force=True)      # 正在播这个动作也要从头演一遍
        return True

    def trigger_interaction(self, kind: str, *, emit: bool = True) -> bool:
        """触发一次萌系互动（摸头 / 戳脸 / 投喂 / 欢呼）：切专属动图 + 果冻弹跳 + 粒子 + 可选发信号。"""
        kind = str(kind or "").strip()
        self._last_interact_clock = self._role_clock
        if kind == "pet":
            self._tilt_target = 4.5 if (self._particle_seed % 2 == 0) else -4.5
            ok = self.play_emotion("pet", BALL_INTERACT_MS)
        elif kind == "poke":
            ok = self.play_emotion("poke", BALL_INTERACT_MS)
        elif kind == "snack":
            ok = self.play_emotion("snack", BALL_INTERACT_MS)
        elif kind == "cheer":
            ok = self.play_emotion("cheer", BALL_INTERACT_MS)
        elif kind == "wake":
            self._trigger_bounce(0.052)
            self._spawn_particles("bubble", 4)
            ok = True
        else:
            return False
        if emit:
            self.interacted.emit(kind)
        return ok

    def _trigger_bounce(self, amp: float = 0.048) -> None:
        """启动一次阻尼 Q 弹果冻形变（严格收敛，不越出窗口安全边距）。"""
        self._squash_age = 0.0
        self._squash_amp = max(0.0, min(0.068, float(amp)))

    def set_dock_preview(self, active: bool) -> None:
        """拖动悬浮球悬停在桌面小组件上方时淡化透明气泡，预览即将脱泡入住效果。"""
        active = bool(active)
        if active == self._dock_preview:
            return
        self._dock_preview = active
        self.update()

    def trigger_bubble_pop(self) -> None:
        """从小组件拎出时播放一次透明气泡充气展开动效。"""
        self._bubble_pop_age = 0.0
        self._trigger_bounce(0.062)
        self._spawn_particles("bubble", 6)
        self.update()

    def begin_external_drag(self, global_pos: QPoint) -> None:
        """从小组件内直接按住拎出：立刻显示带透明气泡的悬浮球并进入拖拽态。"""
        self._cancel_dock()
        self._dock_preview = False
        sz = self._ball_size
        target = QPoint(int(global_pos.x() - sz // 2), int(global_pos.y() - sz // 2))
        self.move(target)
        self._press_pos = QPoint(global_pos)
        self._press_origin = QPoint(target)
        self._last_drag_x = int(global_pos.x())
        self._drag_distance = 0
        self._drag_announced = True
        self._pressed = True
        self._dragging = True
        self._hover = False
        self._last_interact_clock = self._role_clock
        self.show()
        self.raise_()
        self._sync_avatar(force=True)
        self.trigger_bubble_pop()

    def update_external_drag(self, global_pos: QPoint) -> None:
        """小组件拎出拖拽过程中每帧同步球位与惯性倾摆。"""
        if not self._dragging:
            return
        sz = self._ball_size
        now_x = int(global_pos.x())
        step_x = now_x - self._last_drag_x
        self._last_drag_x = now_x
        self._drag_distance += abs(step_x)
        self._tilt_target = max(-13.5, min(13.5, -step_x * 0.95))
        self.move(int(global_pos.x() - sz // 2), int(global_pos.y() - sz // 2))
        self.dragged.emit(self.x(), self.y())

    def finish_external_drag(self, edge_dock_enabled: bool) -> None:
        """小组件拎出后在桌面松手：退出拖拽、落位并按需靠边吸附。"""
        self._press_pos = None
        self._press_origin = None
        self._pressed = False
        self._dragging = False
        self._dock_preview = False
        self._tilt_target = 0.0
        self._last_interact_clock = self._role_clock
        self._sync_avatar(force=True)
        self._trigger_bounce(0.058)
        self._spawn_particles("bubble", 5)
        self.handle_drop(edge_dock_enabled)
        self.update()

    def cancel_external_drag(self) -> None:
        """拎出一半又放回小组件时，静默结束外部拖拽并隐藏球窗口。"""
        self._press_pos = None
        self._press_origin = None
        self._pressed = False
        self._dragging = False
        self._dock_preview = False
        self._tilt_target = 0.0
        self.hide()

    def _spawn_particles(self, kind: str, count: int) -> None:
        """在球体安全区内发射少量萌系矢量粒子（零外部素材、自动消散）。"""
        if not self._particles_enabled:
            return
        rect = self._ball_rect()
        cx, cy = rect.center().x(), rect.center().y()
        r = max(16.0, rect.width() * 0.36)
        palette = {
            "heart": ("#FF79B0", "#FFA3C7", "#FF5E9E"),
            "star": ("#FFD45E", "#7AD3FF", "#FFE88F"),
            "flower": ("#FF99C8", "#FFD166", "#FFB5D8"),
            "bubble": ("#8CD6FF", "#BEE8FF", "#69C0FF"),
            "ripple": ("#FF9F7A",),
        }.get(kind, ("#7AD3FF",))
        for _ in range(max(1, int(count))):
            self._particle_seed += 1
            s = self._particle_seed
            if kind == "ripple":
                self._particles.append({
                    "kind": "ripple",
                    "x": cx,
                    "y": cy,
                    "vx": 0.0,
                    "vy": 0.0,
                    "age": 0.0,
                    "life": 0.42,
                    "size": rect.width() * 0.39,
                    "color": palette[0],
                    "rot": 0.0,
                })
                continue
            # 沿球体上半外弧发射（避开脸部五官），既清晰可爱又不挡表情
            ang = ((s * 137.5) % 156.0 - 168.0) * math.pi / 180.0
            dist = r * (0.74 + 0.24 * ((s * 31) % 10) / 10.0)
            px = cx + math.cos(ang) * dist
            py = cy + math.sin(ang) * dist * 0.82
            vx = math.cos(ang) * (4.5 + (s % 5) * 1.8)
            vy = -(10.0 + (s % 4) * 3.2)
            self._particles.append({
                "kind": kind,
                "x": px,
                "y": py,
                "vx": vx,
                "vy": vy,
                "age": 0.0,
                "life": 0.85 + (s % 4) * 0.14,
                "size": 3.4 + (s % 3) * 0.85,
                "color": palette[s % len(palette)],
                "rot": ((s * 47) % 360) - 180.0,
            })
        if len(self._particles) > 18:
            self._particles = self._particles[-18:]

    @property
    def emotion_key(self) -> str:
        """当前正在演的情绪动作（空串 = 没有）。"""
        return self._emotion_key

    def _sync_avatar(self, force: bool = False) -> None:
        """把当前播放的动图换成该状态对应的那套（状态没变就什么都不做）。"""
        if not self._movies:
            return
        wanted = self._pick_avatar_key()
        if not force and wanted == self._avatar_key:
            return
        if self._movie is not None:
            self._movie.stop()
        self._avatar_key = wanted
        self._movie = self._movies.get(wanted)
        self._avatar_source = self._avatar_sources.get(wanted, QRect())
        if self._movie is not None and self.isVisible():
            self._movie.start()
        self._apply_movie_speed()
        self.update()

    @property
    def avatar_key(self) -> str:
        """当前播放的是哪套动作（测试与排查用）。"""
        return self._avatar_key

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if self._movie is not None and self._movie.state() != QMovie.Running:
            self._movie.start()
        self._role_timer.start()
        # 自愈：可见时才开始自检（隐藏窗口的命中测试没有意义）。显示后先延迟自检
        # 一次 —— Qt 刚映射窗口时 layered 表面未必已经画好，太早测会误判。
        self._heal_timer.start()
        self._bind_screen_signals()
        QTimer.singleShot(BALL_HEAL_FIRST_CHECK_MS, self.heal_now)

    def hideEvent(self, event):  # noqa: N802
        # 球藏起来就别再烧帧了（常驻的小动图没必要在不可见时继续跑）
        if self._movie is not None:
            self._movie.stop()
        # 悬停动画/摇摆、角色节拍也要一起收：球不可见时（进程退出前等）鼠标可能
        # 还停在球上，那些定时器会继续重绘一个看不见的窗口。
        self._hover_timer.stop()
        self._hover_anim.stop()
        self._role_timer.stop()
        self._heal_timer.stop()
        self._heal_recheck.stop()
        self._dock_watch.stop()
        self._dock_anim.stop()
        self._hover = False
        self._hover_t = 0.0
        super().hideEvent(event)

    # ---------------------------------------------------------- 可见性自愈
    def heal_now(self) -> None:
        """立刻自检一次：球"应该看得见却看不见"时把窗口拉回来。

        判定见 :func:`_hit_test_top_root`：窗口物理中心点命中的顶层窗口不是自己，
        说明这块分层表面是空的（或被真正更高的窗口压住）。先提回置顶层顶部 + 强制
        重绘，绝大多数情况到这一步就恢复了；不行再延迟复查，由
        `_heal_recheck_surface` 决定要不要重建窗口。
        """
        if not self.isVisible() or self._press_pos is not None:
            return      # 拖动中窗口在动，命中测试没有意义，也不该打断拖动
        hwnd = int(self.winId())
        if not hwnd:
            return
        if self._heal_surface_ok(hwnd):
            self._heal_rebuilds = 0
            self._heal_misses = 0
            return      # 0 = 判断不了（offscreen 平台 / API 不可用），按正常处理
        # 看不到：先提回置顶层顶部 + 强制重绘（被别的置顶窗口临时压住时这一步就好）。
        # 只有**连续**多个节拍都看不到才重建 —— 开始菜单、任务视图这类短暂遮挡不该
        # 把球闪一下；真正的表面失效是持续性的，等 10 秒完全来得及。
        self._heal_misses += 1
        self.raise_()
        self.repaint()
        if self._heal_misses >= BALL_HEAL_MISSES_BEFORE_REBUILD:
            self._heal_recheck.start(BALL_HEAL_RECHECK_MS)

    def _heal_tick(self) -> None:
        """自检节拍（低频）：表面失效不会自己好，得有人推一把。"""
        if time.monotonic() < self._heal_paused_until:
            return
        self.heal_now()

    def _heal_recheck_surface(self) -> None:
        """重绘后复查：还是命中不到自己，就重建 native 窗口。"""
        if not self.isVisible() or self._press_pos is not None:
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        if self._heal_surface_ok(hwnd):
            self._heal_rebuilds = 0     # 恢复了：连续重建计数归零
            self._heal_misses = 0
            return
        now = time.monotonic()
        if now - self._last_heal_rebuild < BALL_HEAL_REBUILD_COOLDOWN_S:
            return                      # 冷却中：下个节拍再看
        self._last_heal_rebuild = now
        self._rebuild_native_window()

    def _heal_hit_points(self) -> list[tuple[int, int]] | None:
        """自愈命中测试的取点（物理像素；None = 用窗口几何中心）。

        **必须多点采样**：球的头像是卡通图，圆内大片像素是透明的（发型、肩膀之间的空隙），
        单点命中一旦落在透明处，`WindowFromPoint` 就会返回下面的窗口 —— 自愈于是把好好的球
        当成"表面失效"，每 20 秒重建一次（2026-12-01 靠边收起上线后实测到，连闪 3 次）。
        取"中心 + 上下左右四个内收点"，正常显示的球至少有一个点落在不透明处。
        """
        dpr = self.devicePixelRatioF() or 1.0
        width, height = int(self.width()), int(self.height())
        if width <= 0 or height <= 0:
            return None
        # 中心 + 上下 + 左右（都往内收过，避开圆角留白与窗口边）
        ratios = ((0.5, 0.5), (0.5, 0.3), (0.5, 0.7), (0.35, 0.5), (0.65, 0.5))
        return [(int(round(width * rx * dpr)), int(round(height * ry * dpr)))
                for rx, ry in ratios]

    def _heal_surface_ok(self, hwnd: int) -> bool:
        """窗口表面还正常吗（True/False）；判断不了时按正常处理。"""
        points = self._heal_hit_points()
        if not points:
            return True
        saw_other = False
        for x, y in points:
            hit = _hit_test_top_root(hwnd, (x, y))
            if hit in (0, hwnd):
                return True         # 命中自己，或平台判断不了
            saw_other = True
        return not saw_other

    def _rebuild_native_window(self) -> None:
        """重建球的 native 窗口：新的 HWND = 新的 layered surface。

        用 `QWindow.destroy()/create()` 真的销毁并重建句柄：Qt 6.11 里
        `setWindowFlags` 在同一窗口类型内只改属性、不换 HWND（实测），换不出新表面。
        重建后窗口会闪一下；连续几次都救不回来（多半是被系统 UI / 全屏应用压着，
        重建也没用）就暂停一阵，别把闪烁变成常态。
        """
        self._heal_rebuilds += 1
        if self._heal_rebuilds > BALL_HEAL_MAX_REBUILDS:
            logger.info(
                "悬浮球重建 %d 次后仍不可见，暂停自愈 %.0f 秒（可能被置顶窗口/全屏应用遮挡）",
                BALL_HEAL_MAX_REBUILDS, BALL_HEAL_PAUSE_S)
            self._heal_paused_until = time.monotonic() + BALL_HEAL_PAUSE_S
            self._heal_rebuilds = 0
            self._heal_misses = 0
            return
        pos = self.pos()
        self._heal_misses = 0
        logger.info("悬浮球窗口表面失效，重建 native 窗口（第 %d 次）", self._heal_rebuilds)
        try:
            handle = self.windowHandle()
            if handle is None:
                return
            # 真的销毁并重建 HWND 才会拿到新的 layered surface：Qt 6.11 里
            # setWindowFlags 在同一窗口类型内只改属性、不换句柄（实测 HWND 不变）。
            handle.destroy()
            handle.create()
            # 重建期间的位置变化不算"被挪走"：否则靠边收起的状态会被丢掉，窗口
            # 一下从窄条弹回整球。重建后按吸附状态把几何重新摆正（见 _apply_dock_geometry）。
            self._dock_moving = True
            try:
                self.move(pos)
            finally:
                self._dock_moving = False
            self.show()
            self.raise_()
            self.update()
            if self._dock_side:
                self._apply_dock_frame()
        except Exception:
            logger.warning("重建悬浮球窗口失败", exc_info=True)

    # ------------------------------------------------------ 显示器 / DPI
    def _bind_screen_signals(self) -> None:
        """把屏幕增删、DPI / 分辨率变化接到自愈上（幂等：只连一次，新屏才补连）。"""
        app = QGuiApplication.instance()
        if app is None:
            return
        if not self._signals_bound:
            for signal in (app.screenAdded, app.screenRemoved, app.primaryScreenChanged):
                signal.connect(self._on_screens_changed)
            self._signals_bound = True
        for screen in app.screens():
            key = id(screen)
            if key in self._bound_screen_ids:
                continue
            try:
                screen.logicalDotsPerInchChanged.connect(self._on_screens_changed, Qt.UniqueConnection)
                screen.geometryChanged.connect(self._on_screens_changed, Qt.UniqueConnection)
            except RuntimeError:
                continue                # 屏幕对象已经销毁（拔掉了）
            self._bound_screen_ids.add(key)

    def _on_screens_changed(self, *_args) -> None:
        """显示器增删 / DPI / 分辨率变了：Qt 会重排几何，但分层表面未必跟着重画。"""
        app = QGuiApplication.instance()
        if app is not None:
            # 仅移除已销毁屏幕的 ID，保留现有屏幕记录 + UniqueConnection，避免信号指数重连
            live_ids = {id(screen) for screen in app.screens()}
            self._bound_screen_ids.intersection_update(live_ids)
        if not self.isVisible():
            return
        self._bind_screen_signals()
        # 靠边收起时先按新屏的可用区重新贴边：拔掉显示器 / 改了分辨率后，原来那条边
        # 可能已经不在任何屏幕上（球"消失"在虚拟桌面外），必须夹回屏幕内。
        if self._dock_side:
            self._reanchor_dock()
            QTimer.singleShot(300, self._reanchor_dock)
        # 延迟一拍：给 Qt 处理 DPR 变化、按新屏重排窗口留时间
        QTimer.singleShot(300, self.heal_now)

    # ---------------------------------------------------------- 靠边收起
    #: 几何约定的完整说明见模块顶部 DOCK_* 注释。这里只强调两条不变量：
    #:   · 吸附期间"贴边的那条边"永远不动（右：avail.right()+1；左：avail.left()），
    #:     尺寸在 DOCK_PEEK_SIZE 与 BALL_SIZE 之间变，长出来的方向是屏内；
    #:   · `expanded_geometry()` 永远报告**展开态**（100×100）的矩形 —— 位置记忆、
    #:     面板与气泡的锚点都按它算，绝不能用窄条的 frameGeometry()。
    @property
    def dock_side(self) -> str:
        """当前吸附在哪一边（"" = 没吸附，窗口就是整球）。测试与排查用。"""
        return self._dock_side

    def expanded_geometry(self) -> QRect:
        """球**展开态**的窗口矩形（ball_size×ball_size，屏幕坐标）。

        收起时窗口只有窄条宽，直接拿 frameGeometry() 去算面板/气泡/位置记忆会错位。
        展开态由"贴边那条边不动 + 纵向中心不动"反推。
        """
        if not self._dock_side or self._dock_avail.isNull():
            return self.frameGeometry()
        sz = self._ball_size
        if self._dock_side == "right":
            x = self._dock_avail.right() + 1 - sz
        else:
            x = self._dock_avail.left()
        y = self._dock_cy - sz // 2
        return QRect(int(x), int(y), sz, sz)

    def dock_side_for(self, frame: QRect | None = None) -> str:
        """这个位置松手该吸附到哪一边（"" = 不吸附）：**球体轮廓**压到可用区左/右边缘。

        2026-12-02 用户反馈"只有碰到边上才隐藏，不要靠近就隐藏"：窗口比球体大一圈
        （四周是 BALL_INSET_REST 的透明留白），按窗口框算 28px 时球体其实离边缘还有
        三十多像素。这里把窗口框按留白内缩成"球体那一块"再比：缝隙 ≤ 0 才算碰到。
        拖动时鼠标能推到屏幕最外侧，所以"真的推到边上"依然轻松可触发，只是不再提前
        一大截就吸走。
        """
        frame = frame or self.frameGeometry()
        avail = screen_available_rect(frame.center())
        inset = int(round(BALL_INSET_REST * (self._ball_size / float(BALL_SIZE))))
        body = frame.adjusted(inset, 0, -inset, 0)
        left_gap = body.left() - avail.left()
        right_gap = avail.right() - body.right()
        left_ok = left_gap <= DOCK_TOUCH_PAD
        right_ok = right_gap <= DOCK_TOUCH_PAD
        if left_ok and right_ok:
            return "left" if left_gap <= right_gap else "right"
        if left_ok:
            return "left"
        if right_ok:
            return "right"
        return ""

    def handle_drop(self, enabled: bool = True) -> None:
        """松手时的落位：靠边收起开着且贴边就吸附并收成窄条，否则恢复成整球。

        吸附**不做动画**（手一松就贴上去、同时收起来）：松手后鼠标通常还停在原处，
        动画过程中球的位置一直在动，反而更容易误触发"鼠标进入 → 又展开"。
        """
        if not enabled:
            self.release_dock()
            return
        frame = self.frameGeometry()
        side = self.dock_side_for(frame)
        if not side:
            self.release_dock()
            return
        self._dock_to(side, frame)

    def dock_if_near(self) -> bool:
        """当前位置贴边就吸附（松手时用）；返回是否真的吸附了。"""
        side = self.dock_side_for()
        if not side:
            return False
        self._dock_to(side)
        return True

    def dock_to(self, side: str) -> bool:
        """按记下来的方向吸附（恢复位置记忆时用，不再看"离边缘多近"）。

        与 `dock_if_near` 的区别：这里**只认用户上次真的收起过**这件事（配置里的
        `ball_dock_side`），位置贴不贴边都照做（多屏 / 改分辨率后位置会被夹动）。
        """
        if side not in ("left", "right"):
            return False
        self._dock_to(side, animate=False)
        return True

    def release_dock(self) -> None:
        """退出吸附：窗口恢复成整球，并挪到"展开态"那个位置（球心不会跳）。"""
        if not self._dock_side:
            return
        target = self.expanded_geometry().topLeft()
        self._cancel_dock()
        super().move(target)
        self.update()

    def set_external_hover(self, active: bool) -> None:
        """记录外部迷你互动条是否正被悬停：悬停互动条时保持靠边球展开。"""
        self._external_hover = bool(active)

    def set_panel_open(self, open_: bool) -> None:
        """记录面板开/关：开着时鼠标移开也不收起；关掉时交给轮询决定要不要收。"""
        self._panel_open = bool(open_)
        if not self._dock_side:
            return
        if self._panel_open:
            self.set_dock_expanded(True)
        elif not self._hover:
            self.set_dock_expanded(False)

    def _dock_to(self, side: str, frame: QRect | None = None, animate: bool = True) -> None:
        """吸附到 side：横向贴边、纵向中心夹进可用区，然后收成贴边的竖条。

        `animate=True`（松手时）从整球动画收回成条，看起来像球被"吸"进屏幕边；
        `animate=False`（启动恢复位置时）直接就位，免得每次启动先闪一下整球。
        """
        frame = frame or self.frameGeometry()
        avail = QRect(screen_available_rect(frame.center()))
        # 纵向中心取"当前球框的中心"：用 top+height/2 而不是 QRect.center()（后者是
        # (left+right)/2，对 100 高的框会少 1px，重启后球会慢慢往上爬）。
        sz = self._ball_size
        cy = frame.top() + frame.height() // 2
        cy = min(max(cy, avail.top() + sz // 2), avail.bottom() + 1 - sz // 2)
        self._dock_side = side
        self._dock_avail = avail
        self._dock_cy = int(cy)
        self._dock_anim.stop()
        self._dock_watch.start()
        if not animate:
            self._dock_progress = 0.0
            self._dock_target = 0.0
            self._apply_dock_frame()
            self._sync_dock_formed(False)
            return
        self._dock_progress = 1.0
        self._dock_target = 1.0
        self._apply_dock_frame()        # 先摆到展开态（贴边、纵向居中）
        self.set_dock_expanded(False)   # 再动画收回成条

    def _dock_frame_size(self, progress: float) -> tuple[int, int]:
        """进度 -> 窗口尺寸：0 是条（BAR_W×BAR_H），1 是球（ball_size×ball_size）。"""
        p = max(0.0, min(1.0, progress))
        sz = self._ball_size
        width = int(round(BAR_W + (sz - BAR_W) * p))
        height = int(round(BAR_H + (sz - BAR_H) * p))
        return width, height

    def _bar_geometry(self) -> QRect:
        """条在屏幕上的矩形（贴边、以 `_dock_cy` 居中）。"""
        if not self._dock_side or self._dock_avail.isNull():
            return QRect()
        x = (self._dock_avail.right() + 1 - BAR_W) if self._dock_side == "right" \
            else self._dock_avail.left()
        return QRect(int(x), int(self._dock_cy - BAR_H // 2), BAR_W, BAR_H)

    def _apply_dock_frame(self) -> None:
        """按当前进度摆窗口：贴边那条边不动、纵向以 `_dock_cy` 为中心。"""
        if not self._dock_side or self._dock_avail.isNull():
            return
        width, height = self._dock_frame_size(self._dock_progress)
        if self._dock_side == "right":
            x = self._dock_avail.right() + 1 - width
        else:
            x = self._dock_avail.left()
        y = self._dock_cy - height // 2
        if (self.width() == width and self.height() == height
                and self.x() == int(x) and self.y() == int(y)):
            return
        self._dock_moving = True
        try:
            if self.width() != width or self.height() != height:
                self.setFixedSize(width, height)
            super().move(int(x), int(y))
        finally:
            self._dock_moving = False
        self.update()

    def _on_dock_progress(self, value) -> None:
        """动画每帧：更新进度并重摆窗口（绘制跟着进度做交叉淡入淡出）。"""
        if not self._dock_side:
            return
        self._dock_progress = max(0.0, min(1.0, float(value)))
        self._apply_dock_frame()

    def _cancel_dock(self) -> None:
        """只清吸附状态（尺寸恢复成整球），不负责摆位置。"""
        self._dock_anim.stop()
        self._dock_watch.stop()
        self._dock_side = ""
        self._dock_avail = QRect()
        self._dock_progress = 1.0
        self._dock_target = 1.0
        self._sync_dock_formed(True)    # 退出吸附就是整球形态：气泡可以回来了
        sz = self._ball_size
        if self.width() != sz or self.height() != sz:
            self._dock_moving = True
            try:
                self.setFixedSize(sz, sz)
            finally:
                self._dock_moving = False

    def _reanchor_dock(self) -> None:
        """换了屏 / 改了分辨率 / 改了球大小：按球心所在屏的可用区重新贴边（纵向也夹回屏内）。"""
        if not self._dock_side:
            return
        frame = self.expanded_geometry()
        avail = QRect(screen_available_rect(frame.center()))
        if avail.isNull():
            return
        sz = self._ball_size
        self._dock_avail = avail
        self._dock_cy = int(min(max(frame.top() + frame.height() // 2, avail.top() + sz // 2),
                                avail.bottom() + 1 - sz // 2))
        self._apply_dock_frame()

    # --- 条 ↔ 球（动画由 `_dock_anim` 驱动，形态切换只由光标轮询决定，见 _on_dock_watch） ---

    def set_dock_expanded(self, expanded: bool, animate: bool = True) -> None:
        """把吸附窗口切到"球"（expanded）或"条"（收起）。

        `animate=False` 用于点击/拖动这种要求"立刻到位"的场景（否则一次单击会落在
        还在长的窗口上，语义会飘）。
        """
        if not self._dock_side:
            return
        target = 1.0 if expanded else 0.0
        self._dock_target = target
        self._sync_dock_formed(target > 0.5)
        if abs(self._dock_progress - target) < 0.001:
            return
        if not animate:
            self._dock_anim.stop()
            self._on_dock_progress(target)
            return
        self._dock_anim.stop()
        self._dock_anim.setStartValue(float(self._dock_progress))
        self._dock_anim.setEndValue(target)
        self._dock_anim.start()

    def is_dock_expanded(self) -> bool:
        """当前是不是"球"形态（含正在展开的动画）。"""
        return bool(self._dock_side) and self._dock_target > 0.5

    def is_dock_collapsed(self) -> bool:
        """当前是不是"收起成条"（含正在收起的动画）：这时球不在画面上。

        气泡（提示 / dsh 状态）一律据此闭嘴 —— 用户 2026-12-09 要求"悬浮球收起来
        就不要再显示气泡"。用**形态意图**而不是动画进度：手一松开始收起，气泡就
        该跟着消失，不必等 190ms 动画走完。
        """
        return bool(self._dock_side) and not self._dock_formed

    def _sync_dock_formed(self, formed: bool) -> None:
        """形态意图翻转时才发 `dock_formed`（每帧/每次轮询调用都不会刷屏）。"""
        formed = bool(formed)
        if formed == self._dock_formed:
            return
        self._dock_formed = formed
        self.dock_formed.emit(formed)

    def _on_dock_watch(self) -> None:
        """吸附期间的低频轮询：按真实光标位置切换形态。

        为什么形态切换只由它决定：
          · 球是**透明卡通头像**，圆内大片是透明像素，分层窗口的透明像素不产生 enterEvent；
          · 窗口尺寸每帧在变，Windows 报的 leave/enter 并不可靠（实测改完尺寸后光标移开
            也可能收不到 leave，球会一直摊开着）。
        收起态把"条 + 10px 余量"当成悬停区（条很细，纯条命中太难），展开态用整球矩形；
        离开展开矩形 6px 以上才收起，留一点滞回不抖。
        """
        if not self._dock_side or not self.isVisible():
            return
        if self._press_pos is not None or self._dragging:
            return          # 拖动中：位置一直在变，别捣乱
        try:
            from PySide6.QtGui import QCursor

            cursor = QCursor.pos()
        except Exception:
            return
        # 用**实际进度**判断当前形态（_dock_target 只表示"正往哪去"）：
        # 展开动画刚起步时（progress<0.5）仍按"条"判定，光标还停在条上就继续展开，
        # 不会因为目标已经是"球"就误走"已展开"分支而卡住。
        if self._dock_progress < 0.5:
            zone = self._bar_geometry().adjusted(-DOCK_HOVER_PAD, -DOCK_HOVER_PAD,
                                                 DOCK_HOVER_PAD, DOCK_HOVER_PAD)
            if zone.contains(cursor):
                self.set_dock_expanded(True)
            return
        frame = self.expanded_geometry()
        if self._panel_open or self._external_hover:
            return
        if frame.adjusted(-6, -6, 6, 6).contains(cursor):
            return          # 边界附近：再等一拍，别抖
        self.set_dock_expanded(False)


    def enterEvent(self, event):  # noqa: N802
        """鼠标移到球上：来一段"角色反应"（放大 + 上浮 + 轻摆 + 动图加速），若正深睡则萌系惊醒。

        只动**绘制**（内缩量/偏移/动图速度），不动窗口几何 —— 球贴屏幕边时窗口被
        挤在屏内，改窗口尺寸反而会让球被裁一半。气泡锚点与面板位置也都按窗口算，
        所以这段动画对它们零影响。

        唯一改窗口几何的是**靠边收起**（DOCK_*）：收起态下鼠标进入贴边那条窄条，
        就立刻展开成整球；同时取消失起计时器（否则刚展开又被收回去）。
        """
        was_sleeping = self._avatar_key == "sleep"
        self._hover = True
        self._last_interact_clock = self._role_clock
        self.set_dock_expanded(True)
        self._start_hover_anim(1.0)
        self._hover_timer.start()
        self._avatar_since = self._role_clock   # 悬停池从"挥手"开始，别一上来就蹦
        self._sync_avatar()          # 悬停 → 换"挥手"那套动作
        self._apply_movie_speed()
        if was_sleeping:
            self.trigger_interaction("wake", emit=True)
        self.hover_changed.emit(True)
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        """移开：平滑回落（速度、放大、摇摆、视线视差都回到静止状态）。

        靠边收起时这里**不决定**形态：窗口尺寸每帧在变，Windows 报的 leave 不可靠
        （实测改完尺寸后光标移开也收不到 leave）。形态切换只由 `_on_dock_watch`
        按真光标位置决定，见那里的说明。
        """
        self._hover = False
        self._look_target_x = 0.0
        self._look_target_y = 0.0
        self._pat_last_x = None
        self._pat_reversals = 0
        self._pat_travel = 0.0
        self._start_hover_anim(0.0)
        self._hover_timer.stop()
        self._avatar_since = self._role_clock   # 回到闲置/思考的池子：从第一套动作重新开始
        self._sync_avatar()          # 回到闲置/思考那套动作
        self._apply_movie_speed()
        self.hover_changed.emit(False)
        self.update()

    # -------------------------------------------------------------- 悬停动画
    def _start_hover_anim(self, target: float) -> None:
        """把悬停进度动画到 target（从当前值出发，来回移动时不会跳）。"""
        self._hover_anim.stop()
        self._hover_anim.setEasingCurve(
            QEasingCurve.OutCubic if target > 0 else QEasingCurve.InOutCubic)
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(float(target))
        self._hover_anim.start()

    def _on_hover_progress(self, value) -> None:
        self._hover_t = float(value)
        self.update()

    def _tick_hover(self) -> None:
        """悬停期间的摇摆相位（只在这一段时间里跑定时器）。"""
        if self._hover_t <= 0.01:
            return
        self._hover_clock += BALL_HOVER_SWAY_STEP
        self.update()

    def _apply_movie_speed(self) -> None:
        """头像动图速度：兴奋 > 思考 > 闲置。

        动作本身已经跟着状态换了（挥手 / 托下巴 / 眨眼，见 `_sync_avatar`），
        速度只是微调"活泼程度" —— 素材节奏是作者调好的，所以三者都接近 100%。
        """
        if self._movie is None:
            return
        try:
            self._movie.setSpeed(self._role_speed())
        except Exception:                      # 素材/实现异常不该影响球的显示
            logger.debug("设置球头像播放速度失败", exc_info=True)

    # -------------------------------------------------------------- 角色状态
    def set_mood(self, mood: str, *, working: bool = False) -> None:
        """设置角色状态（MOOD_IDLE 闲置打瞌睡 / MOOD_THINKING 思考）。

        `working=True` 表示这一轮不只是"干等"——正在跑工具或写正文，思考那档会换成
        "原地小跑"那套动作（比一直托下巴更像在干活）。

        幂等；由 ChatBall 按「dsh 里有没有任务在跑」与「球里是不是正等回音」驱动。
        悬停（兴奋）不在这里 —— 那是鼠标的实时状态，优先级更高，见 `_pick_avatar_key`。
        """
        wanted = MOOD_THINKING if str(mood) == MOOD_THINKING else MOOD_IDLE
        working = bool(working)
        if wanted == self._mood and working == self._working:
            return
        # 状态或动作池变了：动作池的轮换从这一刻重新计时
        self._avatar_since = self._role_clock
        self._last_interact_clock = self._role_clock
        self._mood = wanted
        self._working = working
        self._sync_avatar()          # 换动作（闲置眨眼 / 思考托下巴 / 忙起来小跑）
        self._apply_movie_speed()
        self.update()

    @property
    def mood(self) -> str:
        return self._mood

    @property
    def working(self) -> bool:
        """当前是不是"在干活"（跑工具/写正文）—— 决定思考那档用哪套动作。"""
        return self._working

    def _role_speed(self) -> int:
        if self._hover:
            return BALL_HOVER_SPEED
        if self._emotion_key:
            return 100                 # 情绪动作按素材原速演，别抢节奏
        return BALL_THINK_SPEED if self._mood == MOOD_THINKING else BALL_IDLE_SPEED

    def _tick_role(self) -> None:
        """角色节拍：推进时钟、处理情绪到期、物理微动、粒子与动作池轮换，然后重绘。

        闲置的呼吸、思考的点头/亮起的点、果冻弹跳、拖拽倾摆回正与粒子都靠它 ——
        25fps 重绘一个 100×100 的小窗口，开销与那张常驻动图是同一量级。
        """
        if not self.isVisible():
            return
        dt = BALL_ROLE_TICK_MS / 1000.0
        self._role_clock += dt
        if self._emotion_key and self._role_clock >= self._emotion_until:
            self._emotion_key = ""     # 情绪演完了，回到常态动作
        # 果冻弹簧衰减 + 气泡充气计时 + 倾摆/视线平滑插值
        if self._squash_age < 1.2:
            self._squash_age += dt
        if self._bubble_pop_age < 1.0:
            self._bubble_pop_age += dt
        if not self._dragging:
            self._tilt_target *= 0.78
            if abs(self._tilt_target) < 0.08:
                self._tilt_target = 0.0
        self._tilt_deg += (self._tilt_target - self._tilt_deg) * 0.28
        if abs(self._tilt_deg) < 0.04 and self._tilt_target == 0.0:
            self._tilt_deg = 0.0
        self._look_x += (self._look_target_x - self._look_x) * 0.24
        self._look_y += (self._look_target_y - self._look_y) * 0.24
        # 更新轻量粒子并回收已消散的粒子
        if self._particles:
            alive: list[dict] = []
            for pt in self._particles:
                pt["age"] += dt
                if pt["age"] < pt["life"]:
                    pt["x"] += pt["vx"] * dt
                    pt["y"] += pt["vy"] * dt
                    pt["vx"] *= 0.95
                    alive.append(pt)
            self._particles = alive
        # 每拍都问一次"现在该播哪套"：池子到点会自己换（_sync_avatar 幂等，没变化不做事）
        self._sync_avatar()
        self.update()

    def _role_offset(self, hover_t: float) -> float:
        """这一帧球体的**垂直偏移**（正 = 向下）。悬停（兴奋）优先于 mood。"""
        if hover_t > 0.01:                      # 兴奋：上浮 + 蹦一下
            lift = min(BALL_HOVER_LIFT, BALL_INSET_HOVER)
            hop = abs(math.sin(self._role_clock * math.pi / BALL_HOVER_HOP_S)) * BALL_HOVER_HOP
            return (-lift + hop) * hover_t
        if self._mood == MOOD_THINKING:
            if self._working:
                # 在干活（跑工具/写正文）：小跑的节奏 —— 又快又小的颠簸
                return math.sin(
                    self._role_clock * 2 * math.pi / BALL_BUSY_BOUNCE_S) * BALL_BUSY_BOUNCE
            return math.sin(                    # 干等：慢慢地点头
                self._role_clock * 2 * math.pi / BALL_THINK_NOD_S) * BALL_THINK_NOD
        # 闲置（打瞌睡）：塌下去一点 + 慢呼吸
        return BALL_IDLE_SINK + math.sin(
            self._role_clock * 2 * math.pi / BALL_IDLE_BREATH_S) * BALL_IDLE_BREATH

    def _ball_rect(self) -> QRectF:
        """这一帧球体画在哪（坐标是**窗口自身**的方框）。

        内缩量按悬停进度插值，垂直偏移与左右摇摆按角色状态计算，并严格夹在
        `inset - BALL_GLOW_PAD * scale` 内：为外层柔和呼吸光晕与珍珠描边预留足量
        空间，彻底根治顶部或左右边缘被窗口边界切平的问题。

        吸附期间窗口比球小（条 ↔ 球的动画中）：方框就是窗口里那块方形，**贴边的那一侧
        对齐窗口边**，于是整段动画看起来是"条从屏幕边往外鼓成球"，而不是球在窗口里居中。
        内缩与各种偏移都按 `size / BALL_SIZE` 等比缩放。
        """
        width, height = float(self.width()), float(self.height())
        size = min(width, height) or float(BALL_SIZE)
        if self._dock_side == "right":
            x0 = width - size
        elif self._dock_side == "left":
            x0 = 0.0
        else:
            x0 = 0.0
        y0 = (height - size) / 2.0
        scale = size / float(BALL_SIZE)
        t = max(0.0, min(1.0, self._hover_t))
        inset = (BALL_INSET_REST + (BALL_INSET_HOVER - BALL_INSET_REST) * t) * scale
        safe_pad = BALL_GLOW_PAD * scale
        limit = max(0.0, inset - safe_pad)
        dy = max(-limit, min(limit, self._role_offset(t) * scale))
        raw_sway = 0.0 if self._dragging else math.sin(self._hover_clock) * BALL_HOVER_SWAY * t * scale
        sway = max(-limit, min(limit, raw_sway))
        return QRectF(x0, y0, size, size).adjusted(
            inset + sway, inset + dy, -(inset - sway), -(inset - dy))

    def _current_theme_color(self) -> str:
        """按用户配色设置与当前动作返回水晶泡泡主题色：auto 随心情自动变色，否则用固定主题色。"""
        if self._color_preset and self._color_preset != "auto":
            if self._color_preset in BALL_COLOR_HEX:
                return BALL_COLOR_HEX[self._color_preset]
            if self._color_preset.startswith("#") and QColor(self._color_preset).isValid():
                return self._color_preset
        brand = styles.BRAND.get("chat", styles.ACCENT)
        if self._avatar_key in AVATAR_THEME_COLORS:
            return AVATAR_THEME_COLORS[self._avatar_key]
        return brand

    def _squash_scale(self) -> tuple[float, float]:
        """当前帧的 Q 弹果冻缩放系数 (sx, sy)。"""
        if self._pressed and not self._dragging:
            return 1.032, 0.966
        if self._squash_age < 0.65 and self._squash_amp > 0.001:
            wave = math.exp(-self._squash_age * 7.2) * math.sin(self._squash_age * 26.0)
            k = max(-0.042, min(0.042, wave * self._squash_amp))
            return 1.0 + k, 1.0 - k
        return 1.0, 1.0

    def _paint_crystal_backdrop(self, painter: QPainter, rect: QRectF, accent_hex: str, scale: float) -> None:
        """球内通透玻璃/果冻底晕（画在人物头像背后、圆裁剪内；halo 与 minimal 保持纯净透明）。"""
        preset = self._style_preset
        if preset in ("halo", "minimal"):
            return
        cx, cy = rect.center().x(), rect.center().y()
        radius = rect.width() / 2.0
        is_light = styles.is_light()
        accent = QColor(accent_hex)
        breath = 0.5 + 0.5 * math.sin(self._role_clock * 2.1)
        active = max(self._hover_t, 0.7 if self._emotion_key or self._dragging else 0.0)

        if preset == "candy":
            # 糖果波波：柔和奶油马卡龙粉彩果冻底（上亮下甜）
            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            top_c = QColor(styles.mix("#ffffff", accent_hex, 0.30 if is_light else 0.50))
            top_c.setAlpha(int((92 if is_light else 108) + 20 * active))
            bot_c = QColor(styles.mix("#fff0f7", accent_hex, 0.62 if is_light else 0.75))
            bot_c.setAlpha(int((118 if is_light else 132) + 24 * active))
            grad.setColorAt(0.0, top_c)
            grad.setColorAt(1.0, bot_c)
            painter.setPen(Qt.NoPen)
            painter.setBrush(grad)
            painter.drawEllipse(rect)
            # 顶部果冻柔光
            dome = QRectF(rect.left() + rect.width() * 0.16, rect.top() + rect.height() * 0.05,
                          rect.width() * 0.68, rect.height() * 0.30)
            painter.setBrush(QColor(255, 255, 255, int(92 if is_light else 48)))
            painter.drawEllipse(dome)
            return

        # 默认 crystal：极通透菲涅尔玻璃球内底（中心很透、边缘泛柔和状态色折光）
        glass = QRadialGradient(QPointF(cx, cy - radius * 0.16), radius * 1.06)
        c_mid = QColor(styles.mix("#ffffff", accent_hex, 0.35) if is_light
                       else styles.mix("#182542", accent_hex, 0.38))
        c_mid.setAlpha(int((26 if is_light else 46) + 12 * active))
        c_edge = QColor(styles.mix("#ffffff", accent_hex, 0.65) if is_light
                        else styles.mix("#1e3158", accent_hex, 0.62))
        c_edge.setAlpha(int((54 if is_light else 88) + 22 * active + 10 * breath))
        c_rim = QColor(accent)
        c_rim.setAlpha(int((76 if is_light else 112) + 26 * active))
        glass.setColorAt(0.0, c_mid)
        glass.setColorAt(0.66, c_edge)
        glass.setColorAt(1.0, c_rim)
        painter.setPen(Qt.NoPen)
        painter.setBrush(glass)
        painter.drawEllipse(rect)

        dome_rect = QRectF(
            rect.left() + rect.width() * 0.15,
            rect.top() + rect.height() * 0.04,
            rect.width() * 0.70,
            rect.height() * 0.34,
        )
        dome = QLinearGradient(dome_rect.topLeft(), dome_rect.bottomLeft())
        dome.setColorAt(0.0, QColor(255, 255, 255, int((95 if is_light else 52) + 22 * active)))
        dome.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(dome)
        painter.drawEllipse(dome_rect)

    def _paint_crystal_frame(self, painter: QPainter, rect: QRectF, accent_hex: str, scale: float) -> None:
        """按当前样式预设绘制外圈光晕、反光与边框（所有外扩严格约束在 BALL_GLOW_PAD 内零裁切）。"""
        preset = self._style_preset
        cx, cy = rect.center().x(), rect.center().y()
        radius = rect.width() / 2.0
        accent = QColor(accent_hex)
        breath = 0.5 + 0.5 * math.sin(self._role_clock * 2.1)
        active_boost = max(self._hover_t, 0.75 if self._emotion_key or self._dragging else 0.0)

        # 极简无框：静止时纯透明无边框，悬停或互动时仅现柔和外微光
        if preset == "minimal":
            if active_boost <= 0.05:
                return
            glow_pad = min(2.4 * scale, max(0.8, BALL_GLOW_PAD * scale - 0.8))
            outer_r = radius + glow_pad
            glow = QRadialGradient(QPointF(cx, cy), outer_r)
            edge_ratio = max(0.70, min(0.95, radius / outer_r))
            zero = QColor(accent)
            zero.setAlpha(0)
            ring = QColor(accent)
            ring.setAlpha(int(68 * active_boost))
            glow.setColorAt(0.0, zero)
            glow.setColorAt(max(0.0, edge_ratio - 0.08), zero)
            glow.setColorAt(edge_ratio, ring)
            glow.setColorAt(1.0, zero)
            painter.setPen(Qt.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(cx, cy), outer_r, outer_r)
            return

        # 1. 外层极柔和径向呼吸光晕（严格落在 BALL_GLOW_PAD 内，从球边平滑淡出至 0，零裁切）
        glow_pad = min(2.4 * scale, max(0.8, BALL_GLOW_PAD * scale - 0.8))
        outer_r = radius + glow_pad
        if outer_r > 2.0:
            glow = QRadialGradient(QPointF(cx, cy), outer_r)
            edge_ratio = max(0.70, min(0.95, radius / outer_r))
            inner_c = QColor(accent)
            inner_c.setAlpha(0)
            ring_c = QColor(accent)
            ring_c.setAlpha(int((64 if preset == "candy" else 56) + 52 * active_boost + 18 * breath))
            outer_c = QColor(accent)
            outer_c.setAlpha(0)
            glow.setColorAt(0.0, inner_c)
            glow.setColorAt(max(0.0, edge_ratio - 0.08), inner_c)
            glow.setColorAt(edge_ratio, ring_c)
            glow.setColorAt(1.0, outer_c)
            painter.setPen(Qt.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(cx, cy), outer_r, outer_r)

        # 2. 底部弧形柔和海洋微光托底（仅 crystal / candy 绘制，弱化半身像底边硬切感）
        if preset in ("crystal", "candy"):
            painter.save()
            clip = QPainterPath()
            clip.addEllipse(rect)
            painter.setClipPath(clip)
            bot_glow_rect = QRectF(
                rect.left() + rect.width() * 0.12,
                rect.bottom() - rect.height() * 0.24,
                rect.width() * 0.76,
                rect.height() * 0.28,
            )
            bot_grad = QLinearGradient(bot_glow_rect.topLeft(), bot_glow_rect.bottomLeft())
            c0 = QColor(accent)
            c0.setAlpha(0)
            c1 = QColor(styles.mix("#ffffff", accent_hex, 0.55))
            c1.setAlpha(int((74 if preset == "candy" else 64) + 36 * active_boost))
            bot_grad.setColorAt(0.0, c0)
            bot_grad.setColorAt(1.0, c1)
            painter.setPen(Qt.NoPen)
            painter.setBrush(bot_grad)
            painter.drawEllipse(bot_glow_rect)
            painter.restore()

        # 3. 高光细节：crystal 画月牙+双珍珠点，candy 画俏皮双圆糖果高光
        if preset == "crystal":
            gloss_path = QPainterPath()
            arc_rect = rect.adjusted(3.1 * scale, 2.9 * scale, -3.1 * scale, -2.9 * scale)
            gloss_path.arcMoveTo(arc_rect, 116.0)
            gloss_path.arcTo(arc_rect, 116.0, 36.0)
            painter.setBrush(Qt.NoBrush)
            gloss_pen = QPen(QColor(255, 255, 255, int(130 + 50 * active_boost)), max(1.3, 2.1 * scale))
            gloss_pen.setCapStyle(Qt.RoundCap)
            painter.setPen(gloss_pen)
            painter.drawPath(gloss_path)
            for deg, rad_sz, alpha_base in ((160.0, 1.4, 150), (169.0, 0.85, 110)):
                ang = math.radians(deg)
                dot_r = radius - 3.5 * scale
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(255, 255, 255, int(alpha_base + 45 * active_boost)))
                painter.drawEllipse(
                    QPointF(cx + math.cos(ang) * dot_r, cy - math.sin(ang) * dot_r),
                    max(0.75, rad_sz * scale),
                    max(0.75, rad_sz * scale),
                )
        elif preset == "candy":
            painter.setPen(Qt.NoPen)
            for deg, rad_sz, alpha_base in ((132.0, 3.0, 165), (152.0, 1.5, 145)):
                ang = math.radians(deg)
                dot_r = radius - 5.2 * scale
                painter.setBrush(QColor(255, 255, 255, int(alpha_base + 40 * active_boost)))
                painter.drawEllipse(
                    QPointF(cx + math.cos(ang) * dot_r, cy - math.sin(ang) * dot_r),
                    max(1.0, rad_sz * scale),
                    max(1.0, rad_sz * scale),
                )

        # 4. 立体珍珠边框（crystal / candy 带冰白内高光圈，halo 为清爽单层流光环）
        if preset in ("crystal", "candy"):
            inner_rect = rect.adjusted(1.15 * scale, 1.15 * scale, -1.15 * scale, -1.15 * scale)
            inner_grad = QLinearGradient(inner_rect.topLeft(), inner_rect.bottomRight())
            inner_grad.setColorAt(0.0, QColor(255, 255, 255, int(175 + 55 * active_boost)))
            inner_grad.setColorAt(0.55, QColor(255, 255, 255, int(55 + 30 * active_boost)))
            inner_grad.setColorAt(1.0, QColor(styles.mix("#ffffff", accent_hex, 0.45)))
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(inner_grad, max(0.8, (1.1 if preset == "candy" else 0.9) * scale)))
            painter.drawEllipse(inner_rect)

        rim_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        top_c = QColor(styles.mix("#ffffff", accent_hex, 0.22))
        top_c.setAlpha(int(190 + 55 * active_boost))
        mid_c = QColor(styles.mix("#ffffff", accent_hex, 0.56))
        mid_c.setAlpha(int(170 + 65 * active_boost))
        bot_c = QColor(accent)
        bot_c.setAlpha(int(185 + 65 * active_boost))
        rim_grad.setColorAt(0.0, top_c)
        rim_grad.setColorAt(0.5, mid_c)
        rim_grad.setColorAt(1.0, bot_c)
        painter.setBrush(Qt.NoBrush)
        rim_width = (1.85 if preset == "candy" else 1.40) + 0.35 * active_boost
        painter.setPen(QPen(rim_grad, rim_width * scale))
        painter.drawEllipse(rect)

        # 5. 悬停 / 互动 / 忙碌时沿圆框缓缓绕行的 2 颗微星芒游点（微内收贴圆环，360° 绝不越界）
        if self._particles_enabled and (active_boost > 0.12 or self._working):
            orbit_alpha = max(active_boost, 0.65 if self._working else 0.0)
            orbit_r = max(2.0, radius - 1.3 * scale)
            for idx in range(2):
                ang = self._role_clock * (1.7 if self._working else 1.25) + idx * math.pi
                sx = cx + math.cos(ang) * orbit_r
                sy = cy + math.sin(ang) * orbit_r
                halo = QColor(accent)
                halo.setAlpha(int(105 * orbit_alpha))
                painter.setPen(Qt.NoPen)
                painter.setBrush(halo)
                painter.drawEllipse(QPointF(sx, sy), 1.9 * scale, 1.9 * scale)
                painter.setBrush(QColor(255, 255, 255, int(240 * orbit_alpha)))
                painter.drawEllipse(QPointF(sx, sy), 1.05 * scale, 1.05 * scale)

    def _paint_particles(self, painter: QPainter) -> None:
        """绘制轻量萌系互动粒子（爱心 / 闪星 / 小花 / 水泡 / 戳脸涟漪）。"""
        if not self._particles:
            return
        painter.save()
        for pt in self._particles:
            p = max(0.0, min(1.0, pt["age"] / max(0.05, pt["life"])))
            fade = (1.0 - p) * min(1.0, p * 5.0)
            if fade <= 0.02:
                continue
            color = QColor(pt["color"])
            color.setAlpha(int(235 * fade))
            kind = pt["kind"]
            x, y = pt["x"], pt["y"]
            sz = pt["size"]
            if kind == "ripple":
                r = sz + p * 8.5
                rc = QColor(color)
                rc.setAlpha(int(125 * fade))
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(rc, max(0.8, 1.8 * (1.0 - p))))
                painter.drawEllipse(QPointF(x, y), r, r)
            elif kind == "heart":
                s = sz * (0.82 + 0.28 * (1.0 - p))
                path = QPainterPath()
                path.moveTo(x, y + s * 0.8)
                path.cubicTo(x - s * 1.3, y + s * 0.05, x - s * 1.1, y - s * 0.95, x, y - s * 0.25)
                path.cubicTo(x + s * 1.1, y - s * 0.95, x + s * 1.3, y + s * 0.05, x, y + s * 0.8)
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawPath(path)
            elif kind == "star":
                s = sz * (0.9 + 0.25 * math.sin(p * math.pi))
                star = QPainterPath()
                for k in range(8):
                    ang = k * math.pi / 4.0 + math.radians(pt["rot"])
                    rr = s if k % 2 == 0 else s * 0.36
                    px, py = x + math.cos(ang) * rr, y + math.sin(ang) * rr
                    if k == 0:
                        star.moveTo(px, py)
                    else:
                        star.lineTo(px, py)
                star.closeSubpath()
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                painter.drawPath(star)
            elif kind == "flower":
                s = sz * 0.62
                painter.setPen(Qt.NoPen)
                painter.setBrush(color)
                for k in range(5):
                    ang = k * 2.0 * math.pi / 5.0 + math.radians(pt["rot"])
                    painter.drawEllipse(QPointF(x + math.cos(ang) * s, y + math.sin(ang) * s), s * 0.72, s * 0.72)
                painter.setBrush(QColor(255, 245, 190, int(235 * fade)))
                painter.drawEllipse(QPointF(x, y), s * 0.55, s * 0.55)
            else:  # bubble
                r = sz * (0.75 + 0.35 * p)
                fill = QColor(color)
                fill.setAlpha(int(75 * fade))
                painter.setBrush(fill)
                painter.setPen(QPen(color, 1.0))
                painter.drawEllipse(QPointF(x, y), r, r)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(255, 255, 255, int(200 * fade)))
                painter.drawEllipse(QPointF(x - r * 0.32, y - r * 0.32), r * 0.26, r * 0.26)
        painter.restore()

    def _bar_local_rect(self) -> QRectF:
        """条在**窗口内**的矩形（贴边那条边对齐窗口边、纵向居中）。"""
        width, height = float(self.width()), float(self.height())
        x0 = (width - BAR_W) if self._dock_side == "right" else 0.0
        y0 = (height - BAR_H) / 2.0
        return QRectF(x0, y0, float(BAR_W), float(BAR_H))

    def _paint_dock_bar(self, painter: QPainter, alpha: float) -> None:
        """画贴边的那条：品牌色渐变圆角竖条 + 中间一道很淡的白色"抓手"。"""
        if alpha <= 0.01:
            return
        bar = self._bar_local_rect()
        brand = styles.BRAND.get("chat", styles.ACCENT)
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, alpha)))
        grad = QLinearGradient(bar.topLeft(), bar.bottomLeft())
        grad.setColorAt(0.0, QColor(styles.mix(brand, "#ffffff", 0.22)))
        grad.setColorAt(1.0, QColor(brand))
        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)
        painter.drawRoundedRect(bar, BAR_W / 2.0, BAR_W / 2.0)
        grip = QRectF(bar.center().x() - 1.0, bar.center().y() - BAR_H * 0.16, 2.0, BAR_H * 0.32)
        painter.setBrush(QColor(255, 255, 255, 165))
        painter.drawRoundedRect(grip, 1.0, 1.0)
        painter.restore()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        # 吸附期间：条与球按进度交叉淡入淡出（条淡出、球淡入），窗口尺寸同步变化，
        # 看起来就是"条从边上鼓开成球 / 球收回成条"。
        progress = self._dock_progress if self._dock_side else 1.0
        if self._dock_side and progress < 0.999:
            # 先铺一层**几乎全透明**的底（alpha=2，肉眼看不出来）：layered 窗口按像素
            # alpha 决定吃不吃鼠标，动画中间的透明角落不铺这层就是死的。
            painter.fillRect(self.rect(), QColor(0, 0, 0, 2))
            self._paint_dock_bar(painter, 1.0 - progress)
        if progress <= 0.001:
            painter.end()
            return
        effective_opacity = max(0.0, min(1.0, progress)) * self._ball_opacity
        painter.setOpacity(effective_opacity)
        painter.setClipRect(self.rect())
        rect = self._ball_rect()
        brand = self._current_theme_color()

        # **整颗球都要吃鼠标**（2026-12-01 用户反馈："只有点到大肥鱼才能拖，点到空白处
        # 拖不动"）。球的头像是透明底卡通图，圆内大片像素 alpha=0；Windows 的分层窗口
        # 按像素 alpha 做命中测试，alpha=0 的像素把点击**透传**给下面的窗口 —— 于是只有
        # 落在角色身上的那一小块能按住拖动。
        # 对策：在球底垫一个 alpha=1 的实心圆（肉眼完全看不出来，1/255），圆内每个像素
        # 就都不再是"完全透明"，整颗球都能按住、拖、点。圆外（窗口四角）保持透传。
        if rect.width() > 1 and rect.height() > 1:
            painter.save()
            painter.setOpacity(1.0)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 1))
            painter.drawEllipse(rect)
            painter.restore()
            painter.setOpacity(effective_opacity)

        # 有头像素材：逐帧把「头肩」那一块裁成圆形画出来（叠加 Q 弹形变、拖拽倾摆、鼠标微视差与水晶泡泡框）
        if self._movie is not None:
            pixmap = self._movie.currentPixmap()
            if not pixmap.isNull():
                scale = min(float(self.width()), float(self.height())) / float(BALL_SIZE)
                accent_hex = self._current_theme_color()
                sx, sy = self._squash_scale()
                painter.save()
                # 以球心为中心应用柔和 Q 弹形变与拖拽/摸头微倾摆（控制在小幅度内，不越界）
                if abs(self._tilt_deg) > 0.05 or abs(sx - 1.0) > 0.002 or abs(sy - 1.0) > 0.002:
                    c = rect.center()
                    painter.translate(c)
                    if abs(self._tilt_deg) > 0.05:
                        painter.rotate(self._tilt_deg)
                    if abs(sx - 1.0) > 0.002 or abs(sy - 1.0) > 0.002:
                        painter.scale(sx, sy)
                    painter.translate(-c)

                # 先画圆内通透菲涅尔玻璃底晕 + 大肥鱼高清动图（含极其细腻的鼠标视线微视差）
                # 拎出充气期（_bubble_pop_age < 0.30）：透明气泡从 0.62 弹开到 1.0，拖入预览时淡化气泡
                bubble_alpha = 0.25 if self._dock_preview else 1.0
                bubble_rect = rect
                if self._bubble_pop_age < 0.30:
                    p = min(1.0, self._bubble_pop_age / 0.30)
                    # OutBack 充气弹开
                    overshoot = 1.0 + 0.08 * math.sin(p * math.pi)
                    k = (0.62 + 0.38 * p) * overshoot
                    c_b = rect.center()
                    hw, hh = rect.width() * 0.5 * k, rect.height() * 0.5 * k
                    bubble_rect = QRectF(c_b.x() - hw, c_b.y() - hh, hw * 2.0, hh * 2.0)
                    bubble_alpha *= min(1.0, 0.35 + 0.65 * p)

                clip = QPainterPath()
                clip.addEllipse(rect)
                painter.save()
                painter.setClipPath(clip)
                if bubble_alpha > 0.02:
                    painter.save()
                    painter.setOpacity(painter.opacity() * bubble_alpha)
                    self._paint_crystal_backdrop(painter, bubble_rect, accent_hex, scale)
                    painter.restore()
                draw_rect = rect.translated(self._look_x * scale, self._look_y * scale)
                source = QRectF(self._avatar_source)
                if source.isValid() and not source.isEmpty():
                    painter.drawPixmap(draw_rect, pixmap, source)
                else:
                    painter.drawPixmap(draw_rect, pixmap)
                painter.restore()

                # 再画柔和海洋水晶泡泡外晕、月牙反光、单层珍珠渐变框与活跃星光点
                if bubble_alpha > 0.02:
                    painter.save()
                    painter.setOpacity(painter.opacity() * bubble_alpha)
                    self._paint_crystal_frame(painter, bubble_rect, accent_hex, scale)
                    painter.restore()
                painter.restore()

                # 轻量矢量互动粒子 + 右上角思考小点
                self._paint_particles(painter)
                self._paint_role_decor(painter)
                painter.end()
                return

        # 兜底（没有素材）：渐变圆 + 「鱼」字
        base = brand
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, QColor(styles.mix(base, "#ffffff", 0.18 + 0.12 * self._hover_t)))
        grad.setColorAt(1.0, QColor(base))
        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(rect)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(styles.qc("#ffffff", 0.32 + 0.23 * self._hover_t), 1.4))
        painter.drawEllipse(rect.adjusted(4, 4, -4, -4))
        painter.setPen(QColor("#ffffff"))
        font = QFont(styles.FONT_FAMILY)
        # 字号跟着球径走（收起成小球时也按窗口尺寸缩，别把字撑出窗口）
        font.setPointSize(max(7, int(min(self.width(), self.height()) * 0.30)))
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.drawText(rect, int(Qt.AlignCenter), "鱼")
        self._paint_role_decor(painter)
        painter.end()

    # -------------------------------------------------------------- 状态贴纸
    def _paint_role_decor(self, painter: QPainter) -> None:
        """把"它现在在干嘛"画成球旁边的小标记（在球体之外的空白区，不遮脸）。

        球静止时直径 84px、窗口 100px，右上角有一小块透明区正好放这些小标记。
        悬停（兴奋）时不画：那时球几乎填满窗口，而且动作本身已经说明了一切。
        闲置时不画：打瞌睡的 "Z" 已按要求去掉，只剩思考时的三个点。
        """
        if self._hover_t > 0.05:
            return
        if self._emotion_key:
            return          # 正在演情绪动作（欢呼/垂头）：只留动作本身，别再压一张贴纸
        if self._mood == MOOD_THINKING:
            self._paint_think_dots(painter)

    def _paint_think_dots(self, painter: QPainter) -> None:
        """思考：头顶三个小点轮流亮起（按球尺寸等比落在球体之外的右上角）。"""
        scale = min(float(self.width()), float(self.height())) / float(BALL_SIZE)
        accent = QColor(self._current_theme_color())
        painter.setPen(Qt.NoPen)
        for index in range(BALL_THINK_DOTS):
            phase = ((self._role_clock / BALL_THINK_DOT_S) + index / BALL_THINK_DOTS) % 1.0
            wave = 0.5 + 0.5 * math.sin(phase * 2 * math.pi)
            radius = (1.8 + 1.2 * wave) * scale
            cx = (76.0 + index * 9.0) * scale
            cy = (13.0 + (1.0 - wave) * 1.5) * scale
            halo = QColor(accent)
            halo.setAlpha(int(110 * (0.25 + 0.70 * wave)))
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(cx - radius * 1.35, cy - radius * 1.35, radius * 2.7, radius * 2.7))
            painter.setBrush(QColor(255, 255, 255, int(255 * (0.35 + 0.65 * wave))))
            painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

    # ------------------------------------------------------------------ 交互
    def move(self, *args) -> None:  # noqa: N802 - 覆盖 QWidget.move(QPoint) / move(int, int)
        """外部把球挪走时，吸附状态自动失效。

        吸附状态下窗口位置是**由贴边不变量算出来的**（宽度一变 x 就跟着变），所以任何
        外部挪动（恢复位置记忆、系统夹取、自测里直接 move）都必须先退出吸附、把宽度
        恢复成整球 —— 否则窄条会挂在旧锚点上，位置越算越偏。

        吸附动画与重建窗口自己挪位置时用 `_dock_moving` 跳过这一步。
        """
        if len(args) == 1:                    # move(QPoint / QPointF)
            target = args[0]
            point = (int(target.x()), int(target.y()))
        elif len(args) >= 2:                  # move(int, int)
            point = (int(args[0]), int(args[1]))
        else:
            super().move(*args)
            return
        if self._dock_side and not self._dock_moving:
            self._cancel_dock()
        super().move(*point)

    def mousePressEvent(self, event):  # noqa: N802
        self._last_interact_clock = self._role_clock
        if event.button() == Qt.MiddleButton:
            # 鼠标中键单击：直接戳大肥鱼脸颊（不影响左键展开/收起对话面板）
            self.trigger_interaction("poke", emit=True)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            # 收起态（条）被点/拖：先把窗口**立刻**展开成整球（保留吸附状态）。
            # 不走动画：这次按下要马上参与"单击 vs 拖动"的判定，窗口还在长的话
            # 命中点会飘（2026-12-01 实测：动画期间按下会变成一次很小的拖动）。
            self.set_dock_expanded(True, animate=False)
            self._press_pos = event.globalPosition().toPoint()
            self._press_origin = self.pos()
            self._last_drag_x = self._press_pos.x()
            self._drag_distance = 0
            self._drag_announced = False
            self._pressed = True
            self._dragging = False
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def _track_head_pat(self, local_pos: QPointF) -> None:
        """识别滑头摸头手势：光标在球体上半部来回水平轻抚即可触发摸头杀。"""
        if self._dock_side and self._dock_progress < 0.8:
            return
        now = time.monotonic()
        # 视线微跟随（光标相对球心轻微偏移，上限 ±2.0px）
        cx, cy = self.width() / 2.0, self.height() / 2.0
        self._look_target_x = max(-2.0, min(2.0, (local_pos.x() - cx) * 0.055))
        self._look_target_y = max(-1.6, min(1.6, (local_pos.y() - cy) * 0.045))

        # 摸头判定区：球的上半部分（发带与头顶区域）
        if local_pos.y() > self.height() * 0.56 or local_pos.y() < 4.0:
            self._pat_last_x = None
            return
        x = float(local_pos.x())
        if self._pat_last_x is None:
            self._pat_last_x = x
            self._pat_window_start = now
            self._pat_reversals = 0
            self._pat_travel = 0.0
            self._pat_last_dir = 0
            return
        if now - self._pat_window_start > BALL_PAT_WINDOW_S:
            self._pat_window_start = now
            self._pat_reversals = 0
            self._pat_travel = 0.0
            self._pat_last_dir = 0
        dx = x - self._pat_last_x
        if abs(dx) < 1.5:
            return
        self._pat_last_x = x
        self._pat_travel += abs(dx)
        direction = 1 if dx > 0 else -1
        if self._pat_last_dir and direction != self._pat_last_dir:
            self._pat_reversals += 1
            # 跟着抚摸方向轻轻歪头
            self._tilt_target = 3.8 * direction
        self._pat_last_dir = direction
        if (self._pat_reversals >= BALL_PAT_MIN_REVERSALS
                and self._pat_travel >= BALL_PAT_MIN_TRAVEL
                and now >= self._pat_cooldown_until):
            self._pat_cooldown_until = now + BALL_PAT_COOLDOWN_S
            self._pat_reversals = 0
            self._pat_travel = 0.0
            self.trigger_interaction("pet", emit=True)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._press_pos is None or self._press_origin is None:
            self._track_head_pat(event.position())
            return
        now = event.globalPosition().toPoint()
        delta = now - self._press_pos
        if not self._dragging and abs(delta.x()) + abs(delta.y()) < DRAG_MIN_DIST:
            return
        if not self._dragging:
            # 真的要拖了：先退出吸附（宽度已是整球，位置不变），才能自由摆放
            self._cancel_dock()
            self._dragging = True
            self._sync_avatar(force=True)
            self._spawn_particles("bubble", 3)
        step_x = now.x() - self._last_drag_x
        self._last_drag_x = now.x()
        self._drag_distance += abs(step_x)
        # 根据水平拖拽速度做可爱的物理惯性倾摆（拎着荡秋千感）
        self._tilt_target = max(-13.5, min(13.5, -step_x * 0.95))
        if (not self._drag_announced and self._drag_distance > 28
                and time.monotonic() >= self._drag_bubble_cooldown):
            self._drag_announced = True
            self._drag_bubble_cooldown = time.monotonic() + 5.0
            self.interacted.emit("drag")
        self.move(self._press_origin + delta)
        self.dragged.emit(self.x(), self.y())
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.LeftButton:
            super().mouseReleaseEvent(event)
            return
        was_dragging = self._dragging
        drag_dist = self._drag_distance
        self._press_pos = None
        self._press_origin = None
        self._pressed = False
        self._dragging = False
        self._tilt_target = 0.0
        self._last_interact_clock = self._role_clock
        if was_dragging:
            self._sync_avatar(force=True)
            self._trigger_bounce(0.056)
            self._spawn_particles("bubble", 4)
            self.dropped.emit(self.x(), self.y())
            if drag_dist > 45 and not self._dock_side and self.isVisible():
                self.interacted.emit("land")
        else:
            self._trigger_bounce(0.042)
            self.clicked.emit()
        event.accept()

    def wheelEvent(self, event):  # noqa: N802
        """滚轮互动：向上滚投喂小鱼干，向下滚戳戳脸 / 逗她蹦一下。"""
        dy = event.angleDelta().y()
        if dy == 0:
            super().wheelEvent(event)
            return
        now = time.monotonic()
        if now < self._wheel_cooldown_until:
            event.accept()
            return
        self._wheel_cooldown_until = now + 0.9
        if dy > 0:
            self.trigger_interaction("snack", emit=True)
        else:
            self.trigger_interaction("poke" if self._avatar_key != "poke" else "cheer", emit=True)
        event.accept()

    def contextMenuEvent(self, event):  # noqa: N802
        self.menu_requested.emit(event.globalPos())
        event.accept()


# ---------------------------------------------------------------- 气泡渲染
#: 划词「对话」入口把来源标记拼在正文最前面（见 app.py 的 parts 拼接）。
#: 它跟用户自己的话同字号同颜色地摆在气泡里，看着就像用户手打的一行字，
#: 所以渲染时单独提出来做小标题。
_SELECTION_TAGS = ("【我选中的内容】", "【选中的内容】")


def _split_selection_mark(text: str) -> tuple[str, str]:
    """剥掉正文开头的「选中的内容」来源标记，返回 (小标题, 正文)。"""
    raw = str(text or "")
    for tag in _SELECTION_TAGS:
        if raw.startswith(tag):
            return "选中的内容", raw[len(tag):].lstrip("\r\n")
    return "", raw


def _bubble_body_html(text: str) -> str:
    """用户消息正文：空行分段，段内保留原样换行与缩进（pre-wrap）。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    chunks = [chunk for chunk in raw.split("\n\n") if chunk.strip()]
    return "".join(
        f'<div style="margin:0 0 5px 0;white-space:pre-wrap;">{_html.escape(chunk)}</div>'
        for chunk in chunks
    )


def _user_bubble_html(text: str) -> str:
    """用户气泡：左边一条强调竖条 + 淡底，正文另起一块。

    2026-12-01 用户反馈「对话内容渲染的太丑了」：原来是一个满宽的四个边框盒子，
    正文里还混着「【我选中的内容】」标记，跟助手那条无框正文放在一起，两边轻重
    完全不对称。现在拆成「来源小标题 + 正文」，字号 / 行高与助手正文（13px / 172%）
    对齐。

    为什么用 table 而不是 div + border-left：实测 QTextDocument 只能把 `border-left`
    画在文字行上，画不成一条贯穿整块高度的竖条；`<td bgcolor>` 则是完整渲染的。
    """
    label, body = _split_selection_mark(text)
    title = "我" + (f" · {label}" if label else "")
    fill = styles.mix(styles.SURFACE, styles.ACCENT, 0.10)
    return (
        f'<table width="97%" cellspacing="0" cellpadding="0" border="0"'
        f' style="margin:14px 0 0 0;">'
        f'<tr><td width="3" bgcolor="{styles.ACCENT}"></td>'
        f'<td bgcolor="{fill}" style="padding:5px 10px 6px 10px;">'
        f'<div style="color:{styles.TEXT_FAINT};font-size:10px;margin-bottom:3px;">'
        f'{title}</div>'
        f'<div style="color:{styles.TEXT};font-size:13px;line-height:165%;">'
        f'{_bubble_body_html(body)}</div>'
        f'</td></tr></table>'
    )


class BallPanel(FloatingWindow):
    """对话面板：对话区 + 输入框 + 「历史 / ＋ 新建 / 联系大肥鱼 / 收起」。"""

    send_to_dsh = Signal(str)      # 整段对话（transcript）
    request_collapse = Signal()
    #: 打开「待办 / 日历 / 收藏」快速入口（参数是选项卡名：todo / calendar / favorite，空串=上次的）
    open_hub = Signal(str)
    #: 回答完成 / 失败 —— 面板没开着时，ChatBall 据此弹一条消息提示
    answer_done = Signal()
    answer_failed = Signal(str)
    #: 请求**真的发出去了**（不是"用户点了发送"）—— 球据此冒一条"等一个回音"
    answer_started = Signal()

    def __init__(self, cfg, client, parent=None, store: BallChatStore | None = None):
        super().__init__(parent, rounded=True, non_activate=False)
        self.cfg = cfg
        self.client = client
        self.store = store or BallChatStore(
            Path(config.DATA_DIR) / CHATS_FILE,
            limit=int(cfg.get("ball_history_limit", DEFAULT_HISTORY_LIMIT)
                      or DEFAULT_HISTORY_LIMIT),
        )
        #: 请求用的消息（不含 system）—— 从历史里"当前那条对话"接着来
        self.messages: list[dict] = [dict(m) for m in self.store.active_chat().get("messages", [])]
        #: 渲染用的流水（role, text）；role ∈ user / assistant / error
        self.transcript_rows: list[tuple[str, str]] = _rows_from_messages(self.messages)
        self._job = None
        self._job_conns: list = []
        self._streaming = False
        self._thinking = ""
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(RENDER_THROTTLE_MS)
        self._render_timer.timeout.connect(self._render)

        self.setWindowTitle("随手问 · 悬浮球")
        self.card.setStyleSheet(styles.BASE_QSS)
        self.resize(PANEL_WIDTH, PANEL_HEIGHT)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        title = QLabel("随手问")
        title.setObjectName("TitleText")
        self.model_label = QLabel("")
        self.model_label.setObjectName("SubText")
        self.model_label.setStyleSheet(
            f"color: {styles.TEXT_FAINT}; font-size: 10px; background: transparent;")
        head.addWidget(title)
        head.addSpacing(2)
        head.addWidget(self.model_label)
        head.addStretch(1)
        self.hub_button = GradientButton("待办 · 日程", base=styles.ACCENT, parent=self.card,
                                         height=24, font_size=10, ghost=True, radius=8,
                                         min_width=0)
        self.hub_button.setToolTip("打开「待办 · 日历 · 收藏」（与 DSH 侧栏共享同一份数据）")
        self.hub_button.clicked.connect(lambda: self.open_hub.emit(""))
        head.addWidget(self.hub_button)
        self.body.addLayout(head)

        from .utils import open_safe_external_url

        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(False)
        self.browser.setOpenLinks(False)
        self.browser.anchorClicked.connect(open_safe_external_url)
        self.browser.setPlaceholderText("输入问题，立即开始轻对话")
        self.body.addWidget(self.browser, 1)

        self.input_edit = QTextEdit()
        self.input_edit.setPlaceholderText("说点什么…（Enter 发送，Shift+Enter 换行）")
        self.input_edit.setFixedHeight(64)
        self.input_edit.installEventFilter(self)
        self.body.addWidget(self.input_edit)

        self.status_label = QLabel("")
        self.status_label.setObjectName("Hint")
        self.body.addWidget(self.status_label)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(6)
        self.btn_send_dsh = GradientButton("转入 DSH", base=styles.BRAND.get("chat", styles.ACCENT),
                                           height=30, font_size=11)
        self.btn_send_dsh.setToolTip("将当前对话记录发送至 DSH 新建主会话继续处理")
        self.btn_send_dsh.clicked.connect(self._emit_transcript)
        self.btn_new = GradientButton("＋ 新建", base=styles.ACCENT,
                                      height=30, font_size=11, ghost=True)
        self.btn_new.setToolTip("开一条新对话（当前这条会存进历史，可随时切回来）")
        self.btn_new.clicked.connect(self.new_session)
        self.btn_history = GradientButton("历史", base=styles.ACCENT,
                                          height=30, font_size=11, ghost=True)
        self.btn_history.setToolTip(f"最近 {self.store.limit} 条对话：点一条切回去接着聊")
        self.btn_history.clicked.connect(self._show_history)
        self.btn_collapse = GradientButton("收起", base=styles.ACCENT,
                                           height=30, font_size=11, ghost=True)
        self.btn_collapse.clicked.connect(self.request_collapse.emit)
        foot.addWidget(self.btn_send_dsh)
        foot.addStretch(1)
        foot.addWidget(self.btn_history)
        foot.addWidget(self.btn_new)
        foot.addWidget(self.btn_collapse)
        self.body.addLayout(foot)

        self.refresh_model_label()

    # ------------------------------------------------------------------ 主题
    def apply_theme(self) -> None:
        super().apply_theme()
        # Markdown 渲染出来的 HTML 带**内联配色**，换主题必须整段重画
        self.model_label.setStyleSheet(
            f"color: {styles.TEXT_FAINT}; font-size: 10px; background: transparent;")
        self._render()

    def refresh_model_label(self) -> None:
        self.model_label.setText(f"{self.cfg.get('chat_model', '')}")

    # ------------------------------------------------------------------ 交互
    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.input_edit and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                if event.modifiers() & Qt.ShiftModifier:
                    return False            # Shift+Enter：换行
                self.send_message()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.request_collapse.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focus_input(self) -> None:
        self.input_edit.setFocus()

    # ------------------------------------------------------------------ 对话
    def talk(self, text: str) -> None:
        """把外面带进来的一段文字作为用户消息发出去（划词工具栏的「对话」用）。"""
        text = str(text or "").strip()
        if not text:
            return
        if self._streaming:
            self.status_label.setText("上一条还在回复，等它说完再试（或点「＋ 新建」）")
            return
        self.input_edit.setPlainText(text)
        self.send_message()

    def send_message(self) -> None:
        text = self.input_edit.toPlainText().strip()
        if not text:
            return
        if self._streaming:
            self.status_label.setText("上一条还在回复，请稍候（或点「＋ 新建」开始新对话）")
            return
        if not self.cfg.has_key:
            self._append("error", "还没有配置 API Key：在「划词工具设置 → 模型接口」里填一个。")
            self._render()
            return

        self.input_edit.clear()
        self.transcript_rows.append(("user", text))
        self.messages.append({"role": "user", "content": text})
        self.transcript_rows.append(("assistant", ""))
        self._thinking = ""
        self._streaming = True
        self.status_label.setText("正在回复…")
        self._render_now()

        payload = [{"role": "system", "content": BALL_SYSTEM}, *self.messages]
        try:
            job = self.client.run_chat(payload, meta={"action": "chat", "input": text})
        except Exception as exc:
            logger.exception("悬浮球发起对话失败")
            self._streaming = False
            if self.messages and self.messages[-1].get("role") == "user":
                self.messages.pop()
            if self.transcript_rows and self.transcript_rows[-1] == ("assistant", ""):
                self.transcript_rows.pop()
            self._append("error", f"发起请求失败：{exc}")
            self._render_now()
            return
        self._detach_job_signals()
        self._job = job
        conns = [
            (job.chunk, lambda chunk_text, j=job: self._on_chunk(chunk_text, j)),
            (job.reasoning, lambda thought, j=job: self._on_reasoning(thought, j)),
            (job.done, lambda result, j=job: self._on_done(result, j)),
            (job.failed, lambda message, j=job: self._on_failed(message, j)),
        ]
        for sig, slot in conns:
            sig.connect(slot)
        self._job_conns = conns
        # 回调都挂好、请求确实发出去了，才通知外面"开始等了"
        # （放在 run_chat 成功之后：发起就失败的那条路径已经就地报错了，不该再冒"等一个回音"）
        self.answer_started.emit()

    def _detach_job_signals(self) -> None:
        conns, self._job_conns = self._job_conns, []
        for sig, slot in conns:
            try:
                sig.disconnect(slot)
            except Exception:
                pass

    def _append(self, role: str, text: str) -> None:
        self.transcript_rows.append((role, text))

    def _on_chunk(self, text, job=None) -> None:
        if job is not None and job is not self._job:
            return
        if self.transcript_rows and self.transcript_rows[-1][0] == "assistant":
            self.transcript_rows[-1] = ("assistant", str(text))
        else:
            self._append("assistant", str(text))
        self._thinking = ""      # 正文开始了，思考过程让位
        self._schedule_render()

    def _on_reasoning(self, text, job=None) -> None:
        if job is not None and job is not self._job:
            return
        self._thinking = str(text)
        self._schedule_render()

    def _on_done(self, result, job=None) -> None:
        if job is not None and job is not self._job:
            return
        self._detach_job_signals()
        self._job = None
        self._streaming = False
        self._thinking = ""
        text = str((result or {}).get("text") or "")
        if not text and self.transcript_rows and self.transcript_rows[-1][0] == "assistant":
            text = self.transcript_rows[-1][1]
        if self.transcript_rows and self.transcript_rows[-1][0] == "assistant":
            self.transcript_rows[-1] = ("assistant", text)
        else:
            self._append("assistant", text)
        self.messages.append({"role": "assistant", "content": text})
        elapsed = (result or {}).get("elapsed")
        usage = ((result or {}).get("usage") or {}).get("total_tokens")
        bits = [str(self.cfg.get("chat_model", ""))]
        if elapsed:
            bits.append(f"{elapsed}s")
        if usage:
            bits.append(f"{usage} tok")
        if (result or {}).get("cached"):
            bits.append("缓存命中")
        self.status_label.setText(" · ".join(b for b in bits if b))
        self._render_now()
        self._store_active()          # 一轮完成就把这条对话写进历史
        self.answer_done.emit()

    def _on_failed(self, message, job=None) -> None:
        if job is not None and job is not self._job:
            return
        self._detach_job_signals()
        self._job = None
        self._streaming = False
        self._thinking = ""
        # 失败的这一轮回滚上下文中孤立的 user 消息（避免下次出现连续两条 user）
        if self.messages and self.messages[-1].get("role") == "user":
            self.messages.pop()
        if self.transcript_rows and self.transcript_rows[-1][0] == "assistant" \
                and not self.transcript_rows[-1][1]:
            self.transcript_rows.pop()
        self._append("error", str(message))
        self.status_label.setText("")
        self._render_now()
        self.answer_failed.emit(str(message))

    def _cancel_job(self) -> None:
        self._detach_job_signals()
        if self._job is not None:
            old_job, self._job = self._job, None
            try:
                old_job.cancel()
            except Exception:
                logger.debug("取消球里的请求失败", exc_info=True)
        self._streaming = False
        self._thinking = ""

    def _store_active(self) -> None:
        """把当前这条对话写进历史（空对话会被丢掉，不留空条目）。"""
        try:
            self.store.update_active(self.messages)
        except Exception:
            logger.warning("写入悬浮球历史失败", exc_info=True)

    def new_session(self) -> None:
        """开一条新对话：当前这条先存进历史，然后清空上下文。

        划词工具栏的「对话」每次都经由这里开新一条（2026-11-11 用户要求），
        面板上的「＋ 新建」按钮走的也是同一个方法。
        """
        self._cancel_job()
        self._store_active()
        self.store.new_chat()
        self.messages = []
        self.transcript_rows = []
        self.status_label.setText("")
        self._render_now()

    def switch_chat(self, chat_id: str) -> None:
        """切到历史里的某一条对话，接着聊。"""
        if chat_id == self.store.active:
            return
        self._cancel_job()
        self._store_active()
        chat = self.store.switch(chat_id)
        if chat is None:
            return
        self.messages = [dict(m) for m in chat.get("messages", [])]
        self.transcript_rows = _rows_from_messages(self.messages)
        self.status_label.setText("")
        self._render_now()
        logger.info("悬浮球切到历史对话 %s（%d 条消息）", chat_id, len(self.messages))

    def _show_history(self) -> None:
        """点「历史」：列出最近 N 条，点一条切回去。"""
        from PySide6.QtGui import QCursor

        menu = StyledMenu(parent=self)
        chats = self.store.items[: self.store.limit]
        if not chats:
            menu.addAction("（还没有历史对话）").setEnabled(False)
        for chat in chats:
            mine = chat.get("id") == self.store.active
            label = ("✓ " if mine else "　") + str(chat.get("title") or "（未命名）")
            act = menu.addAction(label)
            act.setEnabled(not mine)
            act.triggered.connect(lambda _=False, cid=chat["id"]: self.switch_chat(cid))
        menu.addSeparator()
        act_clear = menu.addAction("清空历史")
        act_clear.triggered.connect(self._clear_history)
        menu.exec(QCursor.pos())

    def _clear_history(self) -> None:
        """清空历史（当前这条会以一条空白新对话的形式留下）。"""
        self._cancel_job()
        self.store.clear_all()
        self.messages = []
        self.transcript_rows = []
        self.status_label.setText("")
        self._render_now()

    def transcript(self) -> str:
        """把整段对话拼成给 dsh 的正文。"""
        lines: list[str] = ["【我和悬浮球的对话】"]
        for role, text in self.transcript_rows:
            if role == "user":
                lines.append("")
                lines.append(f"我：{text}")
            elif role == "assistant":
                if text.strip():
                    lines.append("")
                    lines.append(f"大肥鱼：{text}")
            elif role == "error":
                continue
        return "\n".join(lines).strip()

    def _emit_transcript(self) -> None:
        self.send_to_dsh.emit(self.transcript())

    # ------------------------------------------------------------------ 渲染
    def _schedule_render(self) -> None:
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _render_now(self) -> None:
        self._render_timer.stop()
        self._render()

    def _render(self) -> None:
        parts: list[str] = []
        for role, text in self.transcript_rows:
            if role == "user":
                parts.append(_user_bubble_html(text))
            elif role == "error":
                parts.append(
                    f'<div style="margin:10px 0;color:{styles.DANGER};font-size:12px;">'
                    f'{_html.escape(text)}</div>'
                )
            else:
                parts.append(
                    f'<div style="margin:16px 0 2px 0;color:{styles.TEXT_FAINT};font-size:10px;">大肥鱼</div>'
                )
                if text.strip():
                    parts.append(markdown_to_html(text))
                else:
                    parts.append(
                        f'<div style="color:{styles.TEXT_DIM};font-size:12px;">'
                        f'{"正在思考…" if self._streaming else "（没有内容）"}</div>'
                    )
        if self._thinking.strip():
            tail = self._thinking.strip()[-400:]
            parts.append(
                f'<div style="margin:8px 0 0 0;color:{styles.TEXT_FAINT};font-size:11px;">'
                f'🧠 {_html.escape(tail)}</div>'
            )
        self.browser.setHtml("".join(parts))
        bar = self.browser.verticalScrollBar()
        bar.setValue(bar.maximum())


class ChatBall(QObject):
    """球 + 面板的组合体：app 只跟它打交道（主题、窗口集合、位置）。"""

    #: 把一整段对话交给 dsh（app 收到后走「联系大肥鱼」那条链路）
    send_to_dsh = Signal(str)
    #: 打开「待办 / 日历 / 收藏」快速入口（面板标题按钮与右键菜单都走这里）
    open_hub = Signal(str)
    request_settings = Signal()
    request_open_main = Signal()
    #: 「刷新 DSH」：只重载 DSH Desktop 的界面窗口（不重启主进程，任务不中断）。
    #: 2026-10-12 从划词工具栏挪到这里 —— 刷新界面与"这次划了什么词"无关，
    #: 放在球右键菜单里更符合"这是 dsh 相关的动作"。
    request_reload_dsh = Signal()
    #: DSH 桌面端本身的退出/重启（由 app 走 dsh_control：脱离进程树的助手去关 DSH）
    request_quit_dsh = Signal()
    request_restart_dsh = Signal()
    #: 桌面小组件的显示开关（勾上/取消勾上，见 src/desk_widget.py）
    toggle_desk_widget = Signal(bool)
    #: 「重启划词工具」：把本进程重启一遍（经 DSH 插件的 supervisor，见 ipc.PLUGIN_COMMANDS）
    request_restart_self = Signal()
    #: 拖球实时移动 / 松手（供 app 判断是否拖入桌面小组件入住）
    ball_drag_moved = Signal(object)
    ball_drop_requested = Signal(object)
    #: 右键菜单快捷入住 / 请出桌面小组件
    request_dock_to_desk = Signal()
    request_undock_from_desk = Signal()

    def __init__(self, cfg, client, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.client = client
        self.store = BallChatStore(
            Path(config.DATA_DIR) / CHATS_FILE,
            limit=int(cfg.get("ball_history_limit", DEFAULT_HISTORY_LIMIT)
                      or DEFAULT_HISTORY_LIMIT),
        )
        self.ball = BallWidget(None)
        self.panel = BallPanel(cfg, client, None, store=self.store)
        #: 消息提示气泡（球旁边自动折行显示全文；点普通气泡仅收起，不误弹对话框）
        self.bubble = BallBubble(None)
        self._bubble_click_opens_panel = False
        self.bubble.clicked.connect(self._on_bubble_clicked)
        #: 悬停迷你互动胶囊（摸头 / 戳脸 / 喂小鱼干 / 抽小签）
        self.action_dock = BallActionDock(None)
        self.action_dock.action_triggered.connect(self.interact)
        self.action_dock.hovered_changed.connect(self._on_action_dock_hover)
        self._dock_show_timer = QTimer(self)
        self._dock_show_timer.setSingleShot(True)
        self._dock_show_timer.setInterval(BALL_ACTION_DOCK_DELAY_MS)
        self._dock_show_timer.timeout.connect(self._maybe_show_action_dock)
        self._dock_hide_timer = QTimer(self)
        self._dock_hide_timer.setSingleShot(True)
        self._dock_hide_timer.setInterval(BALL_ACTION_DOCK_HIDE_MS)
        self._dock_hide_timer.timeout.connect(self._maybe_hide_action_dock)
        self._voice = BubbleVoice()
        self._greeted = False
        #: dsh 各会话的状态气泡（宿主插件**按会话**投递）：一个会话一条，谁都不抢谁的。
        #: 折叠时只露最近活动的那条 + 「+N」，鼠标悬停展开 —— 与 dsh-pet 同一套规矩。
        #: 结构：{session: {"scene", "detail", "line", "at", "terminal", "until"}}
        self._dsh_sessions: dict[str, dict] = {}
        #: 每个会话自己的轮换游标（各自换句，互不影响）
        self._dsh_voices: dict[str, BubbleVoice] = {}
        #: 球自己的提示播到什么时候：这期间 dsh 状态让位（dsh-pet 的 feedback 优先）
        self._local_until = 0.0
        #: 当前气泡里挂的是不是 dsh 状态（false = 球自己的提示，别去动它）
        self._dsh_showing = False
        #: 截图浮层显示期间（app 控制）：不再冒任何气泡；DSH 会话状态照常累积，解除后重画。
        self._bubbles_suppressed = False
        self._dsh_timer = QTimer(self)
        self._dsh_timer.setInterval(DSH_BUBBLE_ROTATE_MS)
        self._dsh_timer.timeout.connect(self._tick_dsh)
        #: 球里的对话是否正等回音（角色状态用：等回音也表现为"思考"）
        self._panel_busy = False
        self.panel.answer_done.connect(lambda: self._set_panel_busy(False, "done"))
        self.panel.answer_failed.connect(lambda _msg: self._set_panel_busy(False, "failed"))
        # 「进行中」这条**面板开着也要冒**：用户发起后正是盯着球等回音的时候。
        # （完成/失败走 _notify_if_hidden：面板就摊在你眼前，答案已经到了，不必再打扰）
        self.panel.answer_started.connect(lambda: self._set_panel_busy(True, "waiting"))
        self.ball.clicked.connect(self.toggle_panel)
        self.ball.dragged.connect(self._on_ball_dragged)
        self.ball.dropped.connect(self._on_ball_dropped)
        self.ball.menu_requested.connect(self._show_menu)
        self.ball.interacted.connect(self._on_ball_interacted)
        self.ball.hover_changed.connect(self._on_ball_hover_changed)
        self.ball.dock_formed.connect(self._on_dock_formed)
        self.panel.request_collapse.connect(self.collapse_panel)
        self.panel.send_to_dsh.connect(self.send_to_dsh)
        self.panel.open_hub.connect(self.open_hub)

        #: 供 app 判定"这是自己的窗口"（点外部收起时不能把球里的点击算成外部）
        self.windows = (self.ball, self.panel, self.bubble, self.action_dock)
        #: 住进桌面小组件后的协同回调（由 app.py 注入；默认 False = 独立悬浮球）
        self._resident_in_desk = False
        self._desk_visible_cb = None
        self._resident_anchor_cb = None
        self._resident_say_cb = None
        self._resident_dsh_cb = None
        self._resident_mood_cb = None
        self._resident_emotion_cb = None
        self._resident_interact_cb = None
        self._drop_handled_externally = False
        # 按配置初始化悬浮球外观（样式 / 大小 / 配色 / 透明度 / 粒子开关）
        self.apply_appearance()

    def apply_appearance(self, overrides: dict | None = None) -> None:
        """应用悬浮球外观配置；传入 overrides 时仅做实时预览，不写磁盘。"""
        src = dict(overrides) if overrides is not None else {}
        def _val(key: str, default):
            return src[key] if key in src else self.cfg.get(key, default)

        self.ball.set_appearance(
            style=str(_val("ball_style", "crystal") or "crystal"),
            size=_val("ball_size", BALL_SIZE),
            color=str(_val("ball_color", "auto") or "auto"),
            opacity=_val("ball_opacity", 100),
            particles_enabled=bool(_val("ball_particles_enabled", True)),
        )
        dock_on = bool(_val("ball_action_dock_enabled", True))
        if not dock_on:
            self._dock_show_timer.stop()
            self.action_dock.hide_now()
            self.ball.set_external_hover(False)
        if self.panel.isVisible():
            self._place_panel()
        if self.bubble.isVisible():
            self.bubble.follow(self.ball.expanded_geometry())

    # ---------------------------------------------------------------- 对话入口
    def talk(self, text: str) -> None:
        """打开面板，并把这段文字作为**一条新对话**的第一条消息发出去。

        划词工具栏的「对话」走这里。2026-11-11 用户要求：**每次和划词工具对话都
        新开一条，不接着上一次的对话窗口继续** —— 旧对话先存进历史（面板上点
        「历史」仍能切回去），然后清空上下文与对话区，再把这次的内容发出去。

        这里不再单独冒「收到你选的那段」：panel.talk() 紧接着就会发请求、由
        answer_started 冒「呼叫大脑中」，两条挤在同一瞬间只会互相覆盖。
        """
        text = str(text or "").strip()
        if not text:
            return
        self.open_panel()
        self.panel.new_session()      # 新开一条：旧对话进历史，上下文/界面一起清空
        self.panel.talk(text)

    # ---------------------------------------------------------------- 显隐
    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self.show()
        else:
            self.hide()

    def set_desk_visible_provider(self, cb) -> None:
        """供右键菜单判断桌面小组件当前是否可见（决定是否提供「住进小组件」快捷项）。"""
        self._desk_visible_cb = cb

    def is_resident_in_desk(self) -> bool:
        """鲸鱼娘当前是否住在桌面小组件内部（无透明悬浮气泡态）。"""
        return self._resident_in_desk

    def mark_drop_handled(self) -> None:
        """由 app 在 ball_drop_requested 槽中调用：声明本次松手已由入住逻辑接管，跳过靠边吸附。"""
        self._drop_handled_externally = True

    def set_resident_in_desk(
        self,
        resident: bool,
        *,
        anchor_cb=None,
        say_cb=None,
        dsh_cb=None,
        mood_cb=None,
        emotion_cb=None,
        interact_cb=None,
    ) -> None:
        """切换「住在桌面小组件内」↔「独立透明悬浮球」协同状态。"""
        resident = bool(resident)
        if resident:
            self._resident_in_desk = True
            self._resident_anchor_cb = anchor_cb
            self._resident_say_cb = say_cb
            self._resident_dsh_cb = dsh_cb
            self._resident_mood_cb = mood_cb
            self._resident_emotion_cb = emotion_cb
            self._resident_interact_cb = interact_cb
            self._dock_show_timer.stop()
            self._dock_hide_timer.stop()
            self.action_dock.hide_now()
            self.ball.set_external_hover(False)
            self.ball.set_dock_preview(False)
            self.bubble.dismiss(immediate=True)
            self.ball.hide()
            self._sync_mood()
            self._render_dsh_bubbles()
            if self.panel.isVisible():
                self._place_panel()
        else:
            self._resident_in_desk = False
            self._resident_anchor_cb = None
            self._resident_say_cb = None
            self._resident_dsh_cb = None
            self._resident_mood_cb = None
            self._resident_emotion_cb = None
            self._resident_interact_cb = None
            self._sync_mood()
            if self.panel.isVisible():
                self._place_panel()
            if self._dsh_sessions and self.ball.isVisible():
                self._render_dsh_bubbles()

    def _anchor_geometry(self) -> QRect:
        """当前大肥鱼所在锚点：住进小组件时用小组件矩形，否则用悬浮球展开矩形。"""
        if self._resident_in_desk and callable(self._resident_anchor_cb):
            try:
                rect = self._resident_anchor_cb()
                if rect is not None and not rect.isNull():
                    return rect
            except Exception:
                logger.debug("读取小组件锚点失败", exc_info=True)
        return self.ball.expanded_geometry()

    def show_context_menu(self, global_pos: QPoint) -> None:
        """供小组件内的鲸鱼娘直接弹出完整悬浮球右键菜单（和大肥鱼自己的右键完全一样）。"""
        self._show_menu(global_pos)

    def show(self) -> None:
        if self._resident_in_desk:
            return
        self._restore_position()
        self.ball.show()
        self.ball.raise_()
        self.ball.heal_now()        # 刚显示出来：立刻自检一次表面有没有真的画出来
        if not self._greeted:            # 第一次露面打个招呼，之后不再重复
            self._greeted = True
            QTimer.singleShot(400, self._greet)

    def _greet(self) -> None:
        """首次露面的招呼。

        这 400ms 里如果已经冒了更相关的提示（比如从工具栏「对话」过来、请求已经
        发了出去，球旁边正挂着「呼叫大脑中」），就别拿招呼把它盖掉。
        """
        if self.bubble.isVisible():
            return
        self.notify("hello")

    def hide(self) -> None:
        self._dock_show_timer.stop()
        self._dock_hide_timer.stop()
        self.action_dock.hide_now()
        self.ball.set_external_hover(False)
        self.collapse_panel()
        # 球都藏起来了，气泡没必要再淡出一次（直接消失）
        self.bubble.dismiss(immediate=True)
        # dsh 状态也一并放下：球不在，留着状态只会在下次露面时冒出一句过时的话
        self._dsh_sessions.clear()
        self._dsh_voices.clear()
        self._local_until = 0.0
        self._dsh_timer.stop()
        self._dsh_showing = False
        self._sync_mood()          # 球都不在了，回到闲置（下次露面从头开始）
        self.ball.hide()

    def is_ball_visible(self) -> bool:
        return self._resident_in_desk or self.ball.isVisible()

    def is_panel_open(self) -> bool:
        return self.panel.isVisible()

    def open_panel(self) -> None:
        self._dock_show_timer.stop()
        self._dock_hide_timer.stop()
        self.action_dock.hide_now()
        self.ball.set_external_hover(False)
        if not self._resident_in_desk:
            if not self.ball.isVisible():
                self.show()
            self.ball.set_panel_open(True)     # 靠边收起：面板开着 → 球留在展开态
        self.panel.refresh_model_label()
        self._place_panel()
        self.panel.show()
        # 再定位一次：多屏 / 混合 DPI 下窗口**映射时**Qt（或系统）会按目标屏的缩放
        # 再调整一次位置，"先 move 再 show"算出来的位置可能被覆盖 —— 那会让
        # frameGeometry() 报告的位置与实际显示位置差出几百像素（2026-10-09 真机日志）。
        self._place_panel()
        self.panel.raise_()
        self.panel.focus_input()

    def collapse_panel(self) -> None:
        if self.panel.isVisible():
            self.panel.hide()
        self.ball.set_panel_open(False)    # 面板收起 → 鼠标不在球上就把窄弧收回去

    def toggle_panel(self) -> None:
        if self.panel.isVisible():
            self.collapse_panel()
        else:
            self.open_panel()

    def _bubbles_allowed(self) -> bool:
        """球旁边现在能不能冒气泡。

        收起成条时球**不在画面上**（条只是贴边的入口），此时任何气泡都该闭嘴：
        用户 2026-12-09 要求"悬浮球收起来就不要再显示气泡"。住进桌面小组件时不算
        收起 —— 那时还没冒的提示走小组件自己的说话回调。
        """
        if self._bubbles_suppressed:
            return False
        if self._resident_in_desk:
            return True
        return self.is_ball_visible() and not self.ball.is_dock_collapsed()

    def set_bubbles_suppressed(self, suppressed: bool) -> None:
        """截图 / 标注期间临时不冒气泡，解除后把 DSH 状态恢复画出来。

        气泡窗口是同级 topmost，晚于浮层 show() 就会盖在冻结画面上面。这里只停显示、
        不清 ``_dsh_sessions``：截图期间会话仍可能在换场景，恢复后要看到最新那条。
        抑制期间 ``notify()`` 在 ``_voice.pick`` 之前就返回，不消耗轮播游标；进入抑制时
        把 ``_local_until`` 清零，免得被收掉的本地提示恢复后继续占位。
        """
        suppressed = bool(suppressed)
        if suppressed == self._bubbles_suppressed:
            return
        self._bubbles_suppressed = suppressed
        if suppressed:
            self._local_until = 0.0
            self._dsh_timer.stop()
            self._dsh_showing = False
            self.bubble.dismiss(immediate=True)
            return
        if not self._bubbles_allowed():
            return
        self._drop_expired_terminals()
        if (not self._dsh_sessions and self._resident_in_desk
                and callable(self._resident_dsh_cb)):
            # 抑制期间最后一条会话到点 / 被撤掉了：恢复时 _render_dsh_bubbles 的
            # “没有会话”分支只看 _dsh_showing（已被清 False），会漏清小组件上的旧文案。
            try:
                self._resident_dsh_cb([], "", False)
            except Exception:
                logger.debug("恢复时清空小组件过期 DSH 状态失败", exc_info=True)
            return
        self._render_dsh_bubbles()

    def _on_dock_formed(self, formed: bool) -> None:
        """靠边收起的形态翻转：收成条立刻收掉气泡；展开回球再把挂着的 dsh 状态画回来。"""
        if formed:
            if self._dsh_sessions and not self._resident_in_desk:
                self._render_dsh_bubbles()
        elif self.bubble.isVisible():
            # 收起是"球从画面上消失"：气泡不走淡出，直接收掉（用户要求收起后别再显示）
            self.bubble.dismiss(immediate=True)

    def _on_bubble_clicked(self) -> None:
        """点击提示气泡：仅在「球内回答完成/失败」提示时打开对话框，其余场景只收起不误弹面板。"""
        if self._bubble_click_opens_panel:
            self._bubble_click_opens_panel = False
            self.open_panel()

    # ---------------------------------------------------------------- 消息提示
    def notify(self, scene: str, duration_ms: int = BUBBLE_TTL_MS) -> None:
        """弹一条消息提示（文案按场景轮换；冷却中、球不可见或收起成条时自动跳过）。"""
        if not self.cfg.get("ball_bubble_enabled", True):
            return
        if not self._bubbles_allowed():
            return
        text = self._voice.pick(scene)
        if text is None:                 # 冷却内：这次不打扰
            return
        scene_accent = {
            "pet": "#FF75AE",
            "poke": "#FF9466",
            "snack": "#F5AE3B",
            "fortune": "#55AEFF",
            "done": "#34C7B4",
            "failed": "#9B8CFF",
            "waiting": "#7D8CFF",
            "drag": "#5BC4FF",
            "land": "#5BC4FF",
            "wake": "#66B2FF",
            "undock": "#5BC4FF",
            "desk_closed": "#66B2FF",
        }.get(scene, "")
        self._bubble_click_opens_panel = scene in ("done", "failed")
        if self._resident_in_desk:
            if callable(self._resident_say_cb):
                try:
                    self._resident_say_cb(text, scene_accent, duration_ms)
                except Exception:
                    logger.debug("通知小组件内鲸鱼娘说话失败", exc_info=True)
        else:
            self.bubble.show_message(text, self.ball.expanded_geometry(), duration_ms, accent=scene_accent)
        # 球自己的提示优先（dsh-pet 的 feedback 优先同理）：dsh 状态先让位、等这条播完再回来。
        # 只 start() 计时器是不够的 —— 任何一次状态重画都会立刻把它顶掉，所以还要记个
        # 有效期，让 _render_dsh_bubbles 在这段时间里主动让位。
        self._local_until = time.monotonic() + duration_ms / 1000.0
        if self._dsh_sessions:
            self._dsh_showing = False
            self._dsh_timer.start()

    # ------------------------------------------------------------ dsh 任务状态
    def _set_panel_busy(self, busy: bool, scene: str) -> None:
        """球里的一轮对话开始 / 结束：更新角色状态，并（按情况）冒一句气泡。

        「进行中」那条**面板开着也要冒**：用户发起后正是盯着球等回音的时候；
        完成/失败只走 `_notify_if_hidden`：面板就摊在眼前，答案已经到了，不必再打扰。
        收尾时顺便演一次情绪动作：答好了蹦一下，没答上来就垂头丧气。
        """
        self._panel_busy = bool(busy)
        if busy:
            self.notify(scene)
        else:
            self._notify_if_hidden(scene)
            emo = "cheer" if scene == "done" else "failed"
            self._emit_emotion(emo)
        self._sync_mood()

    def _emit_emotion(self, name: str, duration_ms: int = AVATAR_EMOTION_MS) -> None:
        if self._resident_in_desk and callable(self._resident_emotion_cb):
            try:
                self._resident_emotion_cb(name, duration_ms)
            except Exception:
                logger.debug("同步小组件内鲸鱼娘情绪失败", exc_info=True)
        else:
            self.ball.play_emotion(name, duration_ms)

    def _sync_mood(self) -> None:
        """角色状态：思考（dsh 有任务在跑，或球里正等回音）/ 闲置（打瞌睡）。

        数据只有两处来源：宿主插件投影的 dsh 会话事件（`_dsh_sessions` 里那些非终态的）
        与球自己的对话（`_panel_busy`）。**悬停（兴奋）不在这里** —— 那是鼠标的实时
        状态，由球窗口自己判断，优先级高于 mood（见 `BallWidget._pick_avatar_key`）。

        `working` 看的是"当前有没有会话正在跑工具/写正文"：是的话思考那档换成
        "原地小跑"那套动作。
        """
        live = [one for one in self._dsh_sessions.values() if not one.get("terminal")]
        busy = bool(getattr(self, "_panel_busy", False)) or bool(live)
        working = any(str(one.get("scene") or "") in DSH_WORKING_SCENES for one in live)
        mood = MOOD_THINKING if busy else MOOD_IDLE
        self.ball.set_mood(mood, working=working)
        if self._resident_in_desk and callable(self._resident_mood_cb):
            try:
                self._resident_mood_cb(mood, working)
            except Exception:
                logger.debug("同步小组件内鲸鱼娘状态失败", exc_info=True)

    def set_dsh_scene(self, scene: str, detail: str = "", session: str = "") -> None:
        """某条 dsh 会话的状态（宿主插件投影后按会话投递，见 lib/dsh-activity.js）。

        **一个会话一条气泡**：多个会话同时跑时不会互相抢（对齐 dsh-pet 的多会话气泡栈
        —— 折叠时显示最近活动的那条 + 「+N」，展开全部）。
        进行中的场景（准备/等待/思考/组织语言/用工具/还有工具在跑/消化结果）：常驻，每
        :data:`DSH_BUBBLE_ROTATE_MS` 换一句；终态（完成/失败/被打断/被截断）：在栈里挂
        :data:`DSH_TERMINAL_MS` 后**整条撤掉**（对齐 dsh-pet 每会话状态机的 settled），
        既不常驻积压、也不会像"一次性提示"那样把别的会话的状态顶掉；
        `idle` / 空场景：这条会话结束了，把它那条撤掉。
        """
        sid = str(session or "").strip() or "-"      # 老协议不带 session：当单会话处理
        scene = str(scene or "").strip()
        if scene in ("", "idle"):
            self._drop_dsh_session(sid)
            return
        if not self.cfg.get("dsh_bubble_enabled", True):
            return
        if not self.is_ball_visible():
            # 球都不在，状态不值得留着（下次露面时冒一句过时的话更糟）
            self._dsh_sessions.clear()
            self._dsh_voices.clear()
            self._local_until = 0.0
            self._dsh_timer.stop()
            self._dsh_showing = False
            return

        voice = self._dsh_voices.get(sid)
        if voice is None:
            voice = BubbleVoice(DSH_BUBBLE_POOLS)
        detail_text = str(detail or "")
        now = time.monotonic()
        prev = self._dsh_sessions.get(sid) or {}
        # 记录本轮起始时刻与工具轨迹，用于长任务时长演进与上下步骤衔接
        is_new_turn = (not prev) or prev.get("terminal") or scene == "prepare"
        started_at = now if is_new_turn else float(prev.get("started_at") or now)
        tool_count = 0 if is_new_turn else int(prev.get("tool_count") or 0)
        last_tool = "" if is_new_turn else str(prev.get("last_tool") or "")
        had_error = False if is_new_turn else bool(prev.get("had_error"))
        if scene == "tool":
            tool_count += 1
            if detail_text:
                last_tool = detail_text
        elif scene == "toolFailed":
            had_error = True
        elif scene in ("writing", "done"):
            had_error = False

        terminal = scene in DSH_TERMINAL_SCENES
        state = {
            "scene": scene,
            "detail": detail_text,
            "line": "",
            "at": now,
            "started_at": started_at,
            "scene_at": now,
            "tool_count": tool_count,
            "last_tool": last_tool,
            "had_error": had_error,
            "ticks": 0,
            "terminal": terminal,
            "until": now + DSH_TERMINAL_MS / 1000.0 if terminal else 0.0,
        }
        state["line"] = _compose_dynamic_dsh_line(scene, detail_text, voice, state, now, is_tick=False)
        if terminal:
            self._dsh_voices.pop(sid, None)          # 终态不轮换，voice 用完即弃
        else:
            self._dsh_voices[sid] = voice
        self._dsh_sessions[sid] = state
        self._trim_dsh_sessions()
        self._render_dsh_bubbles()
        self._sync_mood()
        if terminal:
            # 终态顺便"演"一下：完成 → 蹦一下欢呼；失败/被打断/被截断 → 垂头丧气。
            # （场景变更由 lib/dsh-activity.js 去过重，所以同一终态不会反复触发。）
            self._emit_emotion("cheer" if scene == "done" else "failed")
            # 到点把这条撤掉。不靠 _dsh_timer：它的拍点会被各种重画重置，而且 4 秒那一拍
            # 比终态的 2.4 秒 TTL 还晚。
            QTimer.singleShot(DSH_TERMINAL_MS + 80, self._expire_terminals)

    def _trim_dsh_sessions(self) -> None:
        """栈上限：超出 :data:`MAX_DSH_SESSIONS` 就先丢最早活动的那个（对齐 dsh-pet）。"""
        extra = len(self._dsh_sessions) - MAX_DSH_SESSIONS
        if extra <= 0:
            return
        oldest = sorted(self._dsh_sessions.items(), key=lambda item: item[1]["at"])[:extra]
        for sid, _one in oldest:
            self._dsh_sessions.pop(sid, None)
            self._dsh_voices.pop(sid, None)

    def _drop_expired_terminals(self) -> bool:
        """撤掉挂够时间的终态条目；返回是否撤过（dsh-pet 的 settled 语义）。"""
        now = time.monotonic()
        expired = [sid for sid, one in self._dsh_sessions.items()
                   if one.get("terminal") and now >= float(one.get("until") or 0.0)]
        for sid in expired:
            self._dsh_sessions.pop(sid, None)
        if expired:
            self._sync_mood()          # 最后一条任务撤掉后，球要回到"闲置"
        return bool(expired)

    def _expire_terminals(self) -> None:
        """终态到期（singleShot 到点）：撤掉它，把还在跑的那几条画回来。"""
        if self._drop_expired_terminals():
            self._render_dsh_bubbles()

    def _drop_dsh_session(self, sid: str) -> None:
        self._dsh_voices.pop(sid, None)
        if self._dsh_sessions.pop(sid, None) is None:
            return
        self._render_dsh_bubbles()
        self._sync_mood()

    def _tick_dsh(self) -> None:
        """每 :data:`DSH_BUBBLE_ROTATE_MS` 一拍：给进行中的换一句动态文案、清掉到期的终态、重画。"""
        self._drop_expired_terminals()
        now = time.monotonic()
        for sid, one in self._dsh_sessions.items():
            if one["terminal"]:
                continue
            voice = self._dsh_voices.get(sid)
            if voice is None:
                continue
            one["ticks"] = int(one.get("ticks") or 0) + 1
            # 注意：换句**不算**"有动静"，不动 at —— 否则它会一直霸占折叠时露出的那条
            fresh = _compose_dynamic_dsh_line(
                one["scene"], one["detail"], voice, one, now, is_tick=True
            )
            if fresh:
                one["line"] = fresh
        self._render_dsh_bubbles()

    def _resume_dsh_bubbles(self) -> None:
        """球自己的提示播完了：把 dsh 状态画回来。"""
        self._render_dsh_bubbles()

    def _render_dsh_bubbles(self) -> None:
        """把各会话的状态画成一叠气泡（最近活动的在前，折叠时只露第一条）。"""
        # 每次重画都顺手清掉到期终态：即使 singleShot 那一拍被打断，气泡也不会挂死
        self._drop_expired_terminals()
        now = time.monotonic()
        if not self._bubbles_allowed():
            # 收起成条：球不在画面上，气泡收起来、轮换也先停（2026-12-09 用户要求）；
            # 会话状态**留着**，展开回球时再由 _on_dock_formed 画回来。
            if self.bubble.isVisible():
                self.bubble.dismiss(immediate=True)
            self._dsh_timer.stop()
            self._dsh_showing = False
            return
        if self._dsh_sessions and now < self._local_until:
            # 球自己的提示还在播（dsh-pet 的 feedback 优先）：让它播完，状态随后画回来
            if not self._dsh_timer.isActive():
                self._dsh_timer.start()
            QTimer.singleShot(int((self._local_until - now) * 1000) + 60,
                              self._resume_dsh_bubbles)
            return
        if not self._dsh_sessions:
            self._dsh_timer.stop()
            if self._dsh_showing:
                self._dsh_showing = False
                if self._resident_in_desk and callable(self._resident_dsh_cb):
                    try:
                        self._resident_dsh_cb([], "", False)
                    except Exception:
                        logger.debug("清空小组件内 DSH 状态失败", exc_info=True)
                else:
                    self.bubble.dismiss()
            return
        if not self.cfg.get("dsh_bubble_enabled", True) or not self.is_ball_visible():
            self._dsh_sessions.clear()
            self._dsh_voices.clear()
            self._dsh_timer.stop()
            self._dsh_showing = False
            if self._resident_in_desk and callable(self._resident_dsh_cb):
                try:
                    self._resident_dsh_cb([], "", False)
                except Exception:
                    pass
            return

        rows = sorted(self._dsh_sessions.items(), key=lambda item: item[1]["at"], reverse=True)
        lines = [one["line"] for _, one in rows if one["line"]]
        if not lines:
            return
        live = any(not one["terminal"] for _, one in rows)
        top_scene = str(rows[0][1].get("scene") or "")
        accent = _DSH_SCENE_ACCENTS.get(top_scene, "")
        # 还有会话在跑 → 常驻（duration_ms=0）；只剩终态 → 挂到它自己到期（singleShot 会撤）
        ttl = 0 if live else DSH_TERMINAL_MS
        if self._resident_in_desk:
            if callable(self._resident_dsh_cb):
                try:
                    self._resident_dsh_cb(lines, accent, live)
                except Exception:
                    logger.debug("推送 DSH 状态到小组件失败", exc_info=True)
        else:
            self._bubble_click_opens_panel = False
            self.bubble.show_stack(lines, self.ball.expanded_geometry(), ttl, collapse_above=1, accent=accent)
        self._dsh_showing = True
        self._dsh_timer.start()

    def _notify_if_hidden(self, scene: str) -> None:
        """只在球面板**没开着**时提示 —— 用户正盯着面板，就别再冒泡打扰了。"""
        if not self.panel.isVisible():
            self.notify(scene)

    def apply_theme(self) -> None:
        self.ball.apply_theme()
        self.panel.apply_theme()
        self.bubble.update()
        self.action_dock.update()

    # ---------------------------------------------------------------- 互动玩法
    def interact(self, kind: str) -> None:
        """执行一次大肥鱼互动（来自悬停迷你互动条或右键「和大肥鱼玩」子菜单）。"""
        kind = str(kind or "").strip()
        if self._resident_in_desk and callable(self._resident_interact_cb):
            try:
                self._resident_interact_cb(kind)
            except Exception:
                logger.debug("触发小组件内大肥鱼互动失败", exc_info=True)
            if kind in ("pet", "poke", "snack"):
                self.notify(kind, duration_ms=3400)
            elif kind == "fortune":
                self.notify("fortune", duration_ms=4400)
            return
        if kind in ("pet", "poke", "snack"):
            self.ball.trigger_interaction(kind, emit=False)
            self.notify(kind, duration_ms=3400)
        elif kind == "fortune":
            self.ball.trigger_interaction("cheer", emit=False)
            self.notify("fortune", duration_ms=4400)
        elif kind == "sleep":
            # 主动哄去打个盹：立即将静置时钟回拨到熟睡阈值之前，进入吹泡熟睡
            self.ball._emotion_key = ""
            self.ball._hover = False
            self.ball._last_interact_clock = self.ball._role_clock - BALL_SLEEP_AFTER_S - 1.0
            self.ball._sync_avatar(force=True)
            self.action_dock.hide_now()
            self.ball.set_external_hover(False)

    def _on_ball_interacted(self, kind: str) -> None:
        """球本体直接交互（滑头摸头 / 中键戳脸 / 滚轮喂鱼干 / 拖拽 / 惊醒）的台词响应。"""
        if kind in ("pet", "poke", "snack", "wake"):
            self.notify(kind, duration_ms=3400)
        elif kind in ("drag", "land"):
            self.notify(kind, duration_ms=2600)
        elif kind == "cheer":
            self.notify("fortune", duration_ms=3600)

    def _on_ball_hover_changed(self, hovered: bool) -> None:
        if hovered:
            self._dock_hide_timer.stop()
            if (not self.panel.isVisible() and not self.ball._dragging
                    and (not self.ball.dock_side or self.ball._dock_progress >= 0.85)):
                self._dock_show_timer.start()
        else:
            self._dock_show_timer.stop()
            if not self.action_dock.is_hovered:
                self._dock_hide_timer.start()

    def _on_action_dock_hover(self, hovered: bool) -> None:
        self.ball.set_external_hover(hovered)
        if hovered:
            self._dock_hide_timer.stop()
        elif not self.ball._hover:
            self._dock_hide_timer.start()

    def _maybe_show_action_dock(self) -> None:
        if not bool(self.cfg.get("ball_action_dock_enabled", True)):
            return
        if (not self.ball.isVisible() or not self.ball._hover
                or self.panel.isVisible() or self.ball._dragging):
            return
        if self.ball.dock_side and self.ball._dock_progress < 0.85:
            return
        self.action_dock.show_near(self.ball.expanded_geometry())

    def _maybe_hide_action_dock(self) -> None:
        if self.ball._hover or self.action_dock.is_hovered:
            return
        self.action_dock.hide_soft()

    # ---------------------------------------------------------------- 位置
    def _restore_position(self) -> None:
        from PySide6.QtCore import QRect

        sz = self.ball.ball_size
        saved = str(self.cfg.get("ball_pos", "") or "").strip()
        if saved:
            try:
                x_text, y_text = saved.split(",", 1)
                saved_rect = QRect(int(x_text), int(y_text), sz, sz)
                point = clamp_rect(saved_rect, saved_rect.center())
                self.ball.move(point)
                side = str(self.cfg.get("ball_dock_side", "") or "")
                if self._edge_dock_enabled() and side in ("left", "right"):
                    self.ball.dock_to(side)
                return
            except Exception:
                logger.debug("悬浮球位置记忆不可用（%s），改用默认位置", saved, exc_info=True)
        avail = screen_available_rect()
        self.ball.move(avail.right() - sz - 12, avail.center().y() - sz // 2)

    def _edge_dock_enabled(self) -> bool:
        """悬浮球「靠边收起」默认常开（不在菜单/设置页暴露关闭入口）。"""
        return True

    def save_position(self) -> None:
        """记住位置：存的永远是**展开态**的球位置（收起时窗口只有窄条宽，不能存它），
        外加"当前是不是收在边上、收在哪一边"，下次启动据此原样恢复。"""
        try:
            geo = self.ball.expanded_geometry()
            self.cfg["ball_pos"] = f"{geo.x()},{geo.y()}"
            self.cfg["ball_dock_side"] = self.ball.dock_side
            self.cfg.save()
        except Exception:
            logger.debug("保存悬浮球位置失败", exc_info=True)

    def _place_panel(self) -> None:
        from PySide6.QtCore import QRect

        # 按**展开后**的球矩形定位（住进小组件时按小组件矩形停靠）：
        # 收起时窗口是窄条，用它算出来的面板会贴着屏幕边、跟球错开一大截。
        ball = self._anchor_geometry()
        avail = screen_available_rect(ball.center())
        width, height = self.panel.width(), self.panel.height()
        left = ball.left() - width - PANEL_GAP
        if left < avail.left() + 6:
            left = ball.right() + PANEL_GAP
        top = ball.center().y() - height // 2
        target = clamp_rect(QRect(left, top, width, height), ball.center())
        self.panel.move(target)

    def _on_ball_dragged(self, x: int, y: int) -> None:
        """拖球过程中：面板与气泡都跟着走，迷你互动条立即收起。

        气泡必须**每帧**跟随（用户反馈：以前只有下一条气泡刷新时才跳到新位置，
        拖动中它还停在原地）。`BallBubble.follow` 只重排不重置状态，所以常驻的
        dsh 状态气泡、展开的栈、正在倒计时的提示都不会被打断。
        """
        self._dock_show_timer.stop()
        self.action_dock.hide_now()
        self.ball.set_external_hover(False)
        if self.panel.isVisible():
            self._place_panel()
        self.bubble.follow(self.ball.expanded_geometry())
        self.ball_drag_moved.emit(self.ball.frameGeometry())

    def _on_ball_dropped(self, x: int, y: int) -> None:
        # 先给外部协同层（app.py）一次判定机会：如果松手在桌面小组件上，则直接入住、跳过靠边吸附
        self._drop_handled_externally = False
        self.ball_drop_requested.emit(self.ball.frameGeometry())
        if self._drop_handled_externally:
            self._drop_handled_externally = False
            return
        # 松手先落位（靠边收起开着且贴边就吸附 + 收成窄条），再记位置与重新对齐
        self.ball.handle_drop(self._edge_dock_enabled())
        self.save_position()
        if self.panel.isVisible():
            self._place_panel()
        # 松手再对一次：拖动最后一帧与这里的坐标可能差一点（窗口被系统夹过）
        self.bubble.follow(self.ball.expanded_geometry())

    # ---------------------------------------------------------------- 菜单
    def _set_ball_style(self, style_key: str) -> None:
        """从右键菜单快捷切换悬浮球样式并立即落盘生效。"""
        self.cfg["ball_style"] = style_key
        try:
            self.cfg.save()
        except Exception:
            logger.debug("保存悬浮球样式失败", exc_info=True)
        self.apply_appearance()

    def _set_edge_dock(self, enabled: bool) -> None:
        """切换「靠边收起」：同时联动悬浮球与桌面小组件（无论是否入住）。

        关掉后不吸附也不收起（拖动照旧自由摆放）；重新打开要等下一次松手才吸附 ——
        复位成展开态是为了让用户看清开关确实生效了，而不是还挂着一条窄弧。
        """
        enabled = bool(enabled)
        self.cfg["ball_edge_dock"] = enabled
        self.cfg["desk_widget_edge_dock"] = enabled
        # 关掉时把"上次收在哪一边"也清掉，否则下次打开会突然以收起形态冒出来
        if not enabled:
            self.cfg["ball_dock_side"] = ""
        try:
            self.cfg.save()
        except Exception:
            logger.debug("保存「靠边收起」开关失败", exc_info=True)
        self.ball.release_dock()
        if self.panel.isVisible():
            self._place_panel()

    def _build_menu(self) -> QMenu:
        """构建球右键菜单。

        单独一个方法：菜单项因此成了可以断言的东西（`tools/ball_test.py` 会检查
        「退出 DSH / 重启 DSH」在不在），也不用为了测试去 exec 一个模态菜单。

        球是**常驻组件**：菜单里不再有「隐藏悬浮球 / 退出划词工具」
        （2026-10-13 用户要求 —— 悬浮球随划词工具进程存在，没有单独的启停控制）。
        """
        menu = StyledMenu()
        menu.setToolTipsVisible(True)
        # ① 整个 dsh 的入口 / 拎回桌面 / 陪玩 / 悬浮球样式
        #    **大肥鱼住进小组件后这四项不再列出**（2026-12-14 用户要求）：这四项都有别的入口 ——
        #    打开主窗口在别处、「拎出」是小窝上的按钮、陪玩是小窝的「聊/摸/喂/挑」和直接手势、
        #    气泡样式在球自己（没住进去时）的菜单里。入住态菜单只剩下面几组工具/DSH 的开关。
        self._act_main = None
        self._act_undock_desk = None
        self._act_dock_desk = None
        self._act_play_pet = None
        self._act_play_poke = None
        self._act_play_snack = None
        self._act_play_fortune = None
        self._act_play_sleep = None
        self._style_actions: dict = {}
        self._act_style_more = None
        if not self._resident_in_desk:
            self._act_main = menu.addAction("打开主窗口")
            if callable(self._desk_visible_cb) and self._desk_visible_cb():
                self._act_dock_desk = menu.addAction("住进桌面小组件")
                self._act_dock_desk.setToolTip("脱掉透明气泡住进待办小组件内部（也可直接把悬浮球拖到小组件上）")
            play_menu = menu.addMenu("和大肥鱼玩")
            self._act_play_pet = play_menu.addAction("摸摸头（也可直接滑过头顶）")
            self._act_play_poke = play_menu.addAction("戳戳脸（也可鼠标中键）")
            self._act_play_snack = play_menu.addAction("投喂小鱼干（也可向上滚轮）")
            self._act_play_fortune = play_menu.addAction("抽一句今日小签")
            play_menu.addSeparator()
            self._act_play_sleep = play_menu.addAction("哄大肥鱼打个盹")
            style_menu = menu.addMenu("悬浮球样式")
            current_style = str(self.cfg.get("ball_style", "crystal") or "crystal")
            for skey, slabel, sdesc in BALL_STYLE_CHOICES:
                act = style_menu.addAction(slabel)
                act.setCheckable(True)
                act.setChecked(skey == current_style)
                act.setToolTip(sdesc)
                self._style_actions[act] = skey
            style_menu.addSeparator()
            self._act_style_more = style_menu.addAction("更多大小 / 配色设置…")
            menu.addSeparator()
        # ② 划词工具**自己**的动作（2026-12-01 用户要求重新分组：设置 / 小组件 / 重启
        #    是同一个东西的三个开关，放一组才好找）。原「待办…/日历…/收藏…」三项已删：
        #    那三块从主界面（DSH 侧栏的「日历 · 待办 · 收藏」面板）或球面板标题栏进，不必占菜单位置。
        self._act_settings = menu.addAction("划词工具设置…")
        self._act_desk_widget = menu.addAction("桌面小组件")
        self._act_desk_widget.setCheckable(True)
        self._act_desk_widget.setChecked(bool(self.cfg.get("desk_widget_enabled", True)))
        self._act_desk_widget.setToolTip(
            "在桌面右上角常驻一张小卡片（日程 + 待办/收藏）\n"
            "卡片右上角图钉可固定不贴边收起")
        self._act_restart_self = menu.addAction("重启划词工具")
        self._act_restart_self.setToolTip(
            "把这个程序重启一遍（约 2~5 秒后球会自己回来）。\n"
            "不妨碍 DSH 里的会话与任务。"
        )
        menu.addSeparator()
        # ③ DSH 桌面端自己的动作：刷新 / 重启 / 退出。
        #    「刷新 DSH 界面」2026-10-12 从划词工具栏挪到这里；它管的是 DSH 的界面，
        #    归到这一组才顺手（2026-12-01 用户指出它原来夹在划词工具的动作中间）。
        self._act_reload_dsh = menu.addAction("刷新 DSH 界面")
        self._act_reload_dsh.setToolTip(
            "重新加载 DSH Desktop 的界面窗口（相当于刷新 dsh 界面）。\n"
            "只重载界面，不重启主进程：后台正在跑的会话与任务不中断。"
        )
        # 后果直接写进菜单项文本 —— 不做确认框（那个模态框在本进程里弹不出来，
        # 详见 app._control_dsh 里的说明）。
        self._act_restart_dsh = menu.addAction("重启 DSH（会中断当前任务）")
        self._act_quit_dsh = menu.addAction("退出 DSH（会中断当前任务）")
        return menu

    def _show_menu(self, global_pos: QPoint) -> None:
        """右键菜单入口：带重入闸。

        `menu.exec()` 是模态阻塞的，期间的鼠标事件仍会派发到这里。嵌套进来一次就会
        重建菜单、把 `self._act_*` 与 `self._style_actions` 全换成新对象；外层 exec
        返回后按**身份**比较 `chosen is self._act_main`，于是再也匹配不上，点什么都没反应
        （极端情况还会引用到已随内层菜单析构的 QAction）。
        """
        if getattr(self, "_menu_open", False):
            return
        self._menu_open = True
        try:
            self._show_menu_inner(global_pos)
        finally:
            self._menu_open = False

    def _show_menu_inner(self, global_pos: QPoint) -> None:
        self._dock_show_timer.stop()
        self.action_dock.hide_now()
        self.ball.set_external_hover(False)
        menu = self._build_menu()
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is self._act_main:
            self.request_open_main.emit()
        elif self._act_undock_desk is not None and chosen is self._act_undock_desk:
            self.request_undock_from_desk.emit()
        elif self._act_dock_desk is not None and chosen is self._act_dock_desk:
            self.request_dock_to_desk.emit()
        elif chosen is self._act_play_pet:
            self.interact("pet")
        elif chosen is self._act_play_poke:
            self.interact("poke")
        elif chosen is self._act_play_snack:
            self.interact("snack")
        elif chosen is self._act_play_fortune:
            self.interact("fortune")
        elif chosen is self._act_play_sleep:
            self.interact("sleep")
        elif chosen in getattr(self, "_style_actions", {}):
            self._set_ball_style(self._style_actions[chosen])
        elif chosen is getattr(self, "_act_style_more", None):
            self.request_settings.emit()
        elif chosen is self._act_settings:
            self.request_settings.emit()
        elif chosen is self._act_desk_widget:
            self.toggle_desk_widget.emit(bool(self._act_desk_widget.isChecked()))
        elif chosen is self._act_restart_self:
            self.request_restart_self.emit()
        elif chosen is self._act_reload_dsh:
            self.request_reload_dsh.emit()
        elif chosen is self._act_restart_dsh:
            self.request_restart_dsh.emit()
        elif chosen is self._act_quit_dsh:
            self.request_quit_dsh.emit()
