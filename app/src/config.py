# -*- coding: utf-8 -*-
"""配置读写：API Key、模型、快捷键、界面偏好等。"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APPLICATION_NAME = "SelectTools"

DEFAULTS: dict = {
    "theme": "system",
    "api_key": "",
    "api_base": "https://api.deepseek.com",
    "vision_model": "deepseek-flash",
    "chat_model": "deepseek-flash",
    "target_lang": "中文",
    #: 翻译自动判断方向：原文主体是中文就译成英文，其它（英文 / 日文 / 韩文 /
    #: URL 编码 / Unicode 转义…）就译成中文。**划词翻译与截图翻译都按这条规则**
    #: （截图里的文字本地拿不到，方向由模型看【原文】判断）；关掉则一律译成
    #: target_lang（老行为）。润色不受影响：润色保持原文语言，说明用中文。
    "translate_auto_direction": True,
    # 曾经的 "source_lang"（源语言）与 "temperature"（温度）已删除：
    #   · source_lang 全项目没有任何地方读它 —— 设置页里改了也不会有任何效果；
    #   · temperature 只在"非流式"请求里才会带上，而流式是固定行为（client._spawn），
    #     所以它同样从未生效。设置页不再显示这两项（保留在 DEFAULTS 里只会误导人）。
    "explain_style": "通俗易懂，条理清晰",
    # ---- 朗读（2026-12-10：入口在翻译结果窗「原文」右侧的喇叭按钮）----
    #: 引擎三选一（2026-12-11）：默认 sapi = 本机 Windows SAPI（离线、0.1 秒出声，音质一般；
    #: 用户 2026-12-11 要求默认用它）。edge = Edge 在线（音质最好，要走代理，首字 2~3s）；
    #: deepseek = DeepSeek /v1/tools/tts（国内直连、按字符计费、两个音色）。
    "tts_engine": "sapi",
    #: DeepSeek TTS 音色：stella（女）/ tide（男）
    "tts_voice_id": "stella",
    #: 本机 SAPI 音色名（空 = 自动挑第一个中文音色，例如 Microsoft Huihui）
    "tts_sapi_voice": "",
    # 用 Edge 在线语音（免 Key、覆盖 100+ 语言），协议由 edge-tts 维护。
    #: 音色：空 = 按内容自动选语言音色；也可填任意 Edge 音色名（如 zh-CN-YunxiNeural）
    "tts_voice": "",
    #: 语速（百分比，-50 ~ +100）：0 为正常。
    "tts_rate": 0,
    #: 代理：空 = 自动读 Windows 系统代理；"direct" = 强制直连；也可填 127.0.0.1:7890。
    #: 部分网络直连 speech.platform.bing.com 会 TLS 失败，此时需要代理。
    "tts_proxy": "",
    #: 截图 / 截图翻译的全局快捷键。2026-12-21 起默认 F1（单独按，无需修饰键）。
    #: 旧版本默认 ctrl+alt+z 的配置由 hotkey_f1_migrated 在加载时一次性迁移；
    #: 用户自己改过的其他值不动。
    "hotkey": "f1",
    "hotkey_f1_migrated": False,
    "translate_hotkey": "ctrl+alt+t",
    #: 2026-12-22 起：F4 把当前剪贴板图片钉到桌面；实时字幕仍是 F3。
    #: 旧默认 F2 的一次性迁移见 load() 的 pin_f4_migrated。
    "pin_hotkey": "f4",
    "subtitle_hotkey": "f3",
    "pin_f4_migrated": False,
    #: 实时字幕输入源："system"（系统声音回环）或 "microphone"（默认麦克风）。
    "subtitle_source": "system",
    # GIF 录制：帧率与最长时长（秒）。键列在 DEFAULTS 里，用户手改 config.json 后能保留。
    "gif_fps": 10,
    "gif_max_seconds": 20,
    "toolbar_enabled": True,
    # 是否显示自己的托盘图标。**恒为 False**（2026-09-30）：划词工具成了 DSH Desktop
    # 的外接插件，任务栏/托盘里不再有自己的图标，入口是 dsh 里的 `/select-tools` 命令
    # 与插件本身。这个键保留只为兼容老配置文件，代码不再读它。
    "show_tray_icon": False,
    #: 兼容开关：允许"注入 Ctrl+C 借剪贴板"来读选区。**默认关，而且永远不该打开**。
    #: 默认路径是"无障碍接口（UI Automation）直接读选区"，全程不碰剪贴板；
    #: 只有用户点「复制」或自己按 Ctrl+C 时剪贴板才会被写。
    #: 打开它意味着每次划词都会覆盖用户剪贴板（终端里 Ctrl+C 还是 SIGINT），仅作排查用途。
    "allow_ctrl_c_capture": False,
    #: 双击选词也弹出工具栏：**默认开**（2026-11-21 用户要求）。
    #: 双击通常落在"词"上；读选区走无障碍接口、不注入 Ctrl+C，读不到就什么都不做。
    #: 桌面 / 资源管理器这类文件界面上的双击另有一层排除，不会误弹。
    "capture_double_click": True,
    #: 截图选区确认后（拖动松手 / 单击窗口 / Ctrl+A）立即把选区原图写入剪贴板，
    #: 不需要再点「复制」。默认开；之后再标注并点「复制」时仍会用标注后的图更新剪贴板。
    "screenshot_auto_copy": True,
    #: 单击（不拖选）也当划词：**默认关**。实测日志里 1633 次单击有 1582 次什么都没读到，
    #: 却每次都弹一次工具栏（旧实现还会顺手复制点东西）。想要"点哪翻译哪"可以打开。
    "capture_single_click": False,
    #: 复制弹窗：**默认开**（2026-11-21 用户要求）。你自己按 Ctrl+C / Ctrl+X 复制时
    #: 弹出工具栏 —— 内容是文字就当普通划词工具栏；是文件/图片则只留「联系大肥鱼」
    #: （对着一个文件点"翻译/润色"没有意义）。只读剪贴板，不改写复制的内容。
    "copy_popup_enabled": True,
    #: 图片复制弹窗的完整截图工具条（2026-11-25 用户要求接 Snow Shot）：外部截图工具
    #: 按 Enter 把图写进剪贴板时（没有 Ctrl+C 信号，靠剪贴板序号发现），在光标附近弹
    #: 「截图翻译 / 仅取文字 / 记录 / 复制图片 / 保存图片 / 联系大肥鱼」六个常用按钮
    #: （截图浮层 0.8.0 另加了 标注 / 钉在桌面 / 录制 GIF，这里保持精简不变）。
    #: 自己 Ctrl+C 复制图片也按这个开关走；关掉则回到旧行为
    #: （图片复制只留「联系大肥鱼」）。
    "copy_popup_image_actions": True,
    "min_select_chars": 1,
    # 下面这些是内置固定行为，不提供开关、也不再进配置文件：
    #   · 弹出后恢复原剪贴板内容：临时借用剪贴板读取选中内容，随后还原
    #   · 恢复前核对剪贴板序号：绝不覆盖用户自己按下的 Ctrl+C
    #   · 工具栏不抢焦点：弹出时原窗口保持活动
    #   · 单击（没有拖选）也按划词处理；文件界面上的点击仍被排除
    #   · 结果流式输出（逐字显示）
    "show_original_in_panel": True,
    #: 悬浮球位置记忆（"x,y" 逻辑像素）。空 = 首次使用时贴主屏右沿、垂直居中。
    #: 必须列在这里，否则 Config.save() 不会写它（save 只写 DEFAULTS 里有的键）。
    "ball_pos": "",
    #: 悬浮球「靠边收起」（2026-12-01 用户要求）：球体**真的碰到**屏幕左/右边缘再松手才吸附贴边，
    #: 窗口收成 16px 窄条，鼠标移上去自动展开、移开再收起（见 src/ball.py 的 DOCK_*）。
    #: 关掉后不吸附也不收起，拖到哪就停在哪。切换入口在球的右键菜单里。
    "ball_edge_dock": True,
    #: 上次是不是真的收在边上（"" / "left" / "right"）：松手时记下，下次启动据此恢复。
    #: **不能按"离边缘多近"判断** —— 默认位置本来就贴着右沿，那样每次启动都只剩一条弧。
    "ball_dock_side": "",
    #: 悬浮球外观设置：样式预设 / 直径(px) / 主题配色 / 透明度(%) / 快捷互动条 / 粒子光效。
    "ball_style": "crystal",
    "ball_size": 100,
    "ball_color": "auto",
    "ball_opacity": 100,
    "ball_action_dock_enabled": True,
    "ball_particles_enabled": True,
    #: 桌面小组件（常驻桌面右上角的小卡片：日程 / 待办 / 收藏，见 src/desk_widget.py）。
    #: 开关、位置、当前页签与置顶态都必须列在 DEFAULTS 里，否则 Config.save() 不会写它们。
    #: 入口：悬浮球右键菜单的「桌面小组件」。
    "desk_widget_enabled": True,
    "desk_widget_pos": "",
    "desk_widget_tab": "todo",
    #: 用户拖底部抓手动设定的窗口总高度（含阴影留白，逻辑像素）；0 = 随内容自动。
    #: 双击抓手恢复自动高度时写回 0。窗口高度仍会按当前屏幕可用区夹取。
    "desk_widget_height": 0,
    #: 总在最前（右键菜单「总在最前」）。与下一条的「图钉」是两件事。
    "desk_widget_pinned": True,
    #: 贴边收起（QQ 风格，2026-12-14 用户要求）：拖到屏幕左 / 右 / 上边缘松手就收起成一条细边，
    #: 鼠标移上去滑出、移开再收回。这里是总开关（右键菜单「贴边收起」）。
    "desk_widget_edge_dock": True,
    #: 图钉：钉住 = 永不贴边收起。头上那个 📌 与右键菜单同一个开关。默认不钉住（可贴边收起）。
    "desk_widget_dock_pinned": False,
    #: 上次贴在哪一边（""/left/right/top）：只有用户真的收过一次才记，下次启动照旧以收起形态出现。
    "desk_widget_dock_side": "",
    #: 鲸鱼娘是否已住进桌面小组件（拖入小组件时为 True、拎出来恢复透明悬浮球时为 False）。
    "ball_in_desk_widget": False,
    #: 鲸鱼娘住在小组件内的累计亲密度（摸头 / 喂鱼干 / 勾选待办递增）。
    "desk_whale_affinity": 0,
    #: 悬浮球保留多少条历史对话（面板「历史」最多列这么多条；落盘在
    #: <数据目录>\ball-chats.json）。想多留几段就改这里。
    "ball_history_limit": 10,
    #: 悬浮球的消息提示气泡（球旁边冒一行字）。关掉后球就不再冒泡，
    #: 面板里的内容不受影响。
    "ball_bubble_enabled": True,
    #: dsh 里跑任务时，球旁边也挂一句状态（准备/思考/用工具/完成…，每 4 秒换一句）。
    #: 状态来自宿主插件投影的会话事件（见插件 lib/dsh-activity.js），文案风格参考 dsh-pet。
    "dsh_bubble_enabled": True,
    "max_tokens": 4096,
    # 速度策略 speed（默认）：翻译 0 思考、其它低强度思考
    # 可选：balanced（全部低强度）/ quality（全部默认思考）/ legacy（完全保持旧行为）
    "reasoning_mode": "speed",
    "no_thinking": True,
    "reasoning_effort": "low",
    "thinking_except": "",
    "cache_size": 100,
    "history_limit": 500,
    # 悬浮球是常驻组件（没有 ball_enabled 这样的显隐开关）；「dsh 开机自启动」的
    # 权威值在 DSH 侧写的影子文件里（见 src/autostart_control.py），这里不放对应键。
    # 划词工作空间：划词记录（history.jsonl）与笔记的落点，**同时就是「联系大肥鱼」
    # 对话使用的那个工作区**（插件配置里的 workspace）。留空 = 默认工作区
    # ~/.dsh-select-tool-chat（用户主目录下）。在设置页里可以改。
    "workspace": "",
    #: 上一次的工作空间。改路径时把旧值记在这里，好让记录/笔记跟着搬过去。
    "workspace_prev": "",
    #: 用过的工作空间历史（最多 5 个）。必须列在 DEFAULTS 里，否则 Config.save()
    #: 不会把它写进配置文件（save 只写 DEFAULTS 里有的键）。
    "workspace_prev_list": [],
    # 划词笔记（Markdown 归档，便于人和其它 agent 阅读）
    "notes_path": "",
    "auto_write_notes": True,
    "note_tags": "",
    "notes_section": "划词笔记",
    # ---- 记录（2026-11-23 取代「备注」）----
    # 选中内容交给模型判断该进 待办 / 日历 / 收藏 的哪一格（见 src/hub.py）。
    # **三个落点属于本插件自己的 host 半边（lib/hub/）**，所以这里不再有落点配置：
    # 后端 / 待办文件 / 收藏目录 / 日历地址与账号都读 $DSH_HOME/dsh-personal-hub.json
    # （dsh 侧栏「日历 · 待办 · 收藏」面板保存的那份），日历密码读
    # $DSH_HOME/dsh-caldav-calendar.json。
    # （2026-11-25 删掉 hub_vault / hub_todo / hub_favorites / caldav_url / caldav_user /
    #   caldav_calendar 六个覆盖项：它们从未被填过，只会让人以为要单独配一遍。）
    "caldav_tz": "Asia/Shanghai",
    #: 记录分析完直接写入三个落点；关掉后结果面板上多一个「存入」按钮，点一下才写。
    "record_auto_save": True,
    # 曾经的 "import_api_key_from_files"（从 ~/.claude/settings*.json 自动导入 Key）
    # 已删除（2026-11-21 用户要求）：**Key 只有一个来源 —— 设置页里填的那个**，
    # 即下面这个 api_key。既不翻其它工具的配置，也不再读环境变量。
}


def local_app_dir() -> Path:
    """可写的数据目录，按"每用户、可持久、不在程序目录"的优先级挑选：

        $SELECT_TOOLS_DATA_DIR（DSH 插件注入）→ %LOCALAPPDATA%\\SelectTools
        →  %APPDATA%\\SelectTools  →  ~\\.selecttools  →  %TEMP%\\SelectTools

    **绝不回落到程序目录**（旧实现是 `<程序目录>\\data`）：本程序要打包分发、拷来拷去，
    程序目录里的运行数据会跟着一起走 —— `config.json` 里有 API Key、日志里有用户划过
    的原文、`chat-outbox` 里有发给 dsh 的对话。

    顺序里 `%TEMP%` 排最后：它会被系统清理，只适合"前面几个都写不进去"的极端情况。

    最前面的 `SELECT_TOOLS_DATA_DIR` 由 DSH Desktop 插件（plugins\\dsh-select-tools）
    在拉起本进程时注入：插件要在同一个目录里投命令、读心跳，两边必须锚定同一个位置，
    所以插件说在哪就在哪（写不进去时才退回下面的候选）。
    """
    candidates: list[Path] = []
    injected = os.environ.get("SELECT_TOOLS_DATA_DIR", "").strip()
    if injected:
        candidates.append(Path(injected))
    for env_name in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / APPLICATION_NAME)
    candidates.append(Path.home() / f".{APPLICATION_NAME.lower()}")
    temp = os.environ.get("TEMP") or os.environ.get("TMP")
    if temp:
        candidates.append(Path(temp) / APPLICATION_NAME)
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except Exception:
            continue
    return Path.home() / f".{APPLICATION_NAME.lower()}"


def _plugin_workspace() -> Path | None:
    """插件注入的工作空间（环境变量 `SELECT_TOOLS_WORKSPACE`，读不到返回 None）。

    DSH Desktop 插件在拉起本进程时按自己的 config 注入这个变量
    （`plugins/dsh-select-tools/cordis.patch.yml` 的 `workspace`）——
    这是"划词记录 / 笔记 / 联系大肥鱼对话"最权威的默认落点。
    """
    raw = os.environ.get("SELECT_TOOLS_WORKSPACE", "").strip()
    return Path(raw) if raw else None


#: 默认工作空间目录名（落在用户主目录下，见 default_workspace_dir）
DEFAULT_WORKSPACE_NAME = ".dsh-select-tool-chat"


def default_workspace_dir() -> Path:
    """默认工作空间（划词记录 / 笔记 / 「联系大肥鱼」对话的落点）。

    优先级：
      1. **插件注入的路径**（`SELECT_TOOLS_WORKSPACE`）—— 由 DSH Desktop 插件指定，
         用户没在设置里手改过工作空间时就用它；
      2. **老位置**（程序目录上一级 / 再上一级的 `dsh-select-chat`）—— 它已经存在就
         继续用它，免得把用户已有的记录/笔记劈到两个地方；
      3. **用户主目录下的 `~/.dsh-select-tool-chat`** —— 每台机器自动落在各自的用户
         目录里，既不写程序目录（便携版/D 盘也能跑），也不写系统临时目录。

    （旧版本第 2 条是"读启动器 launcher.config.psd1 的 Workspace"；启动器已经删除，
    该来源同步移除。第 3 条原先是"数据目录下的 workspace"，2026-10-09 按用户要求
    挪到主目录，路径更直观、也方便用户自己备份。）
    """
    injected = _plugin_workspace()
    if injected:
        return injected
    # 老位置：插件安装位置附近若有 `dsh-select-chat` 就继续用它（本机就是
    # <Desktop>\dsh\dsh-select-chat —— 侧栏里注册为「大肥鱼划词」的那个工作区，
    # 用户的划词记录与笔记一直在那儿）。**层级顺序必须与插件侧
    # lib/config.js 的 resolveWorkspace() 完全一致**，否则两边会各说一个地方：
    # 从 app 目录往上逐级找 `dsh-select-chat`（app 的上一级、再上一级…共四级）。
    # （2026-10-12 补上第 3/4 级：以前只找到 plugins 那一级，本机永远命中不了
    # 真实存在的 <Desktop>\dsh\dsh-select-chat，于是记录/笔记与「联系大肥鱼」的
    # 会话分居两处。）
    for legacy in (
        ROOT.parent / "dsh-select-chat",
        ROOT.parent.parent / "dsh-select-chat",
        ROOT.parent.parent.parent / "dsh-select-chat",
        ROOT.parent.parent.parent.parent / "dsh-select-chat",
    ):
        if legacy.exists():
            return legacy
    return Path.home() / DEFAULT_WORKSPACE_NAME


DATA_DIR = local_app_dir()
CONFIG_PATH = DATA_DIR / "config.json"
VISION_CACHE_DIR = DATA_DIR / "vision_cache"
LOG_PATH = DATA_DIR / "select-tools.log"

#: 默认工作空间（动态解析，见 default_workspace_dir）：插件指定的路径 > 老位置 >
#: 用户主目录下的 ~/.dsh-select-tool-chat —— 任何情况都不写程序目录。
#: 划词记录、划词笔记、以及「联系大肥鱼」的对话都归档在它下面。
DEFAULT_WORKSPACE_DIR = default_workspace_dir()
NOTES_FILENAME = "select-tools-notes.md"


def workspace_dir(cfg: "Config | None" = None) -> Path:
    """划词工作空间目录。留空就用默认工作区。"""
    raw = str((cfg or CONFIG).get("workspace", "") or "").strip()
    return Path(raw) if raw else DEFAULT_WORKSPACE_DIR


def history_path(cfg: "Config | None" = None) -> Path:
    """划词记录文件：<工作空间>\\history.jsonl。"""
    return workspace_dir(cfg) / "history.jsonl"


def default_notes_path(cfg: "Config | None" = None) -> Path:
    """笔记默认落点：<工作空间>\\select-tools-notes.md。"""
    return workspace_dir(cfg) / NOTES_FILENAME


def resolved_notes_path(cfg: "Config | None" = None) -> Path:
    """笔记实际落点：notes_path 有值就用它，否则用工作空间里的默认名。"""
    cfg = cfg or CONFIG
    raw = str(cfg.get("notes_path", "") or "").strip()
    return Path(raw) if raw else default_notes_path(cfg)


def _logger():
    """按需取 logger。

    为什么不在顶层 `from .utils import logger`：`utils` 反过来在模块级读
    `config.DATA_DIR`（trace 日志路径），顶层互相 import 会成环。
    """
    try:
        from .utils import logger as _log

        return _log
    except Exception:  # pragma: no cover - 极端情况下退化成标准 logging
        import logging

        return logging.getLogger("select_tools")


def _merge_notes(dest: Path, src: Path) -> bool:
    """把 src 里的笔记记录按 id 合并进 dest（同 id 以 dest 为准）。

    只读两边、整份原子写回；任何异常都返回 False —— 调用方会保留两份文件，
    绝不因为一次合并失败就丢数据。
    """
    try:
        from .notes import NotesArchive
    except Exception:
        return False
    try:
        target = NotesArchive(dest)
        incoming_archive = NotesArchive(src)
        incoming = incoming_archive.parse()
        if not incoming:
            return False
        # 源文件里人写的内容（END 标记后的尾巴 + 无法识别的 ## 区块）必须一起搬过去：
        # 合并成功后调用方会 unlink 源文件，只保留 dest 的 extra 等于把它永久删掉。
        source_extra = incoming_archive._extra_content()
        merged: dict[str, dict] = {r.get("id"): r for r in target.parse() if r.get("id")}
        added = 0
        for record in incoming:
            rid = record.get("id")
            if not rid or rid in merged:
                continue
            merged[rid] = record
            added += 1
        if not added:
            # 记录都已在目标里，但源文件可能还带着人写的内容：这时不能直接返回 True，
            # 否则调用方会 unlink 源文件，那段手写内容就永久没了。
            if not source_extra.strip():
                return True      # 没有新东西，视作合并成功（源文件可以删）
        records = sorted(merged.values(), key=lambda r: str(r.get("time") or ""))
        return target.write_all(records, extra_append=source_extra)
    except Exception:
        return False


def _legacy_workspaces(cfg: "Config") -> list[Path]:
    """用过的工作空间（改过路径时旧值留在 workspace_prev / workspace_prev_list）。

    为什么要有列表：`workspace_prev` 只存一个旧路径，连续切换 A→B→C 时 A 就再也
    扫不到了（若 B 那次迁移失败/中途退出，A 下的记录与笔记会变成永久孤儿）。
    列表最多留最近 5 个，`workspace_prev` 仍然照旧写，兼容老逻辑。
    """
    out: list[Path] = []
    prev = str(cfg.get("workspace_prev", "") or "").strip()
    if prev:
        out.append(Path(prev))
    raw = cfg.get("workspace_prev_list") or []
    if isinstance(raw, str):
        raw = [p for p in raw.split("|") if p.strip()]
    if isinstance(raw, (list, tuple)):
        for item in raw:
            text = str(item or "").strip()
            if text and Path(text) not in out:
                out.append(Path(text))
    return out


def _remember_workspace(cfg: "Config", old_dir: Path) -> None:
    """把"刚离开的那个工作空间"记进历史列表（去重、只留最近 5 个）。"""
    seen: list[str] = []
    for path in [old_dir, *_legacy_workspaces(cfg)]:
        text = str(path)
        if text and text not in seen:
            seen.append(text)
    cfg["workspace_prev_list"] = seen[:5]


def _read_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    except Exception:
        pass
    return out


def _write_jsonl_atomic(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for rec in rows:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def merge_histories(dest: Path, sources: list[Path]) -> tuple[int, int]:
    """把 sources 的记录并进 dest：按 id 去重、按 ts 升序，整份原子写回。

    返回 (并入前 sources 的条数, 写回后的条数)。
    单独抽出来是为了能脱离真实目录做测试 —— 这是唯一会删用户数据的环节。
    """
    dest = Path(dest)
    sources = [Path(p) for p in sources if Path(p) != dest]
    merged: dict = {}
    for src in [dest, *sources]:
        for rec in _read_jsonl(src):
            rid = str(rec.get("id") or "")
            key = rid or f"{rec.get('ts')}|{rec.get('time')}|{rec.get('action')}"
            merged.setdefault(key, rec)
    rows = sorted(merged.values(), key=lambda r: float(r.get("ts") or 0))
    _write_jsonl_atomic(dest, rows)
    return (sum(len(_read_jsonl(s)) for s in sources), len(rows))


def migrate_outputs(cfg: "Config | None" = None) -> dict:
    """把散落在旧位置的「记录 + 笔记」并进当前工作空间，成功后再删掉旧文件。

    为什么要**合并**而不是二选一：程序按「%LOCALAPPDATA% 可写与否」在两个数据目录
    里都跑过，history.jsonl 因此裂成两段互不重叠的记录（本机实测 8 条 + 39 条，
    id 无一重复）。只挑一份就会丢数据，所以按 id 去重后合并。

    幂等：目标已存在时也只是再并一次；旧文件第一次就被删掉了，之后等于空操作。
    也因此**改工作空间时不用另写迁移**：设置页把旧路径记进 workspace_prev，
    下次启动（或当场调用本函数）数据就跟着搬过去了。

    返回一份动作报告，供启动日志与 status 打印。
    """
    cfg = cfg or CONFIG
    ws = workspace_dir(cfg)
    notes_dest = resolved_notes_path(cfg)
    report: dict = {
        "workspace": str(ws),
        "history": "",
        "history_had": 0,
        "history_now": 0,
        "notes": "",
        "removed": [],
    }

    # ---------------------------------------------------------------- 记录
    dest = history_path(cfg)
    sources: list[Path] = []
    # 逐个显式列出“历来可能写过 history.jsonl 的地方”，**不能只靠 DATA_DIR**：
    # DATA_DIR 是按 %LOCALAPPDATA% 可写与否在两者间二选一的，而这两个目录里
    # 可能各留了一段互不重叠的记录，必须都扫到。
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / APPLICATION_NAME / "history.jsonl")
    candidates.append(DATA_DIR / "history.jsonl")
    candidates.append(ROOT / "data" / "history.jsonl")
    for old_ws in _legacy_workspaces(cfg):
        candidates.append(old_ws / "history.jsonl")
    for cand in candidates:
        if cand != dest and cand not in sources:
            sources.append(cand)
    sources = [p for p in sources if p.exists() and p.stat().st_size > 0]

    if sources:
        try:
            had, now = merge_histories(dest, sources)
        except Exception:
            return report            # 写不进去就一个旧文件都不删
        report["history"] = str(dest)
        report["history_had"] = had
        report["history_now"] = now
        for src in sources:
            try:
                src.unlink()
                report["removed"].append(str(src))
            except Exception:
                pass

    # ---------------------------------------------------------------- 笔记
    # 只搬“历来默认的那几处”，用户自己指定的 notes_path 文件不动。
    #
    # 这里**不能**用 `if not notes_dest.exists()` 当守卫：切回一个以前用过、目录里
    # 已经有同名笔记的工作区时，旧笔记既不会被合并也不会被删掉，而 workspace_prev
    # 又被这次切换覆盖 → 用户视角下那份笔记永久消失（文件还在盘上，程序再也不看它）。
    # 现在的做法与 history 对齐：按 id 合并进目标，成功后再删源文件；合并失败就
    # 原样保留两个文件并在报告里说明（绝不丢数据）。
    notes_candidates = [old / NOTES_FILENAME for old in _legacy_workspaces(cfg)]
    notes_candidates.append(ROOT.parent / "dsh-notes" / NOTES_FILENAME)
    for cand in notes_candidates:
        if cand == notes_dest or not cand.exists():
            continue
        try:
            if notes_dest.exists() and notes_dest.stat().st_size > 0:
                merged = _merge_notes(notes_dest, cand)
                report["notes_merged"] = merged
                if not merged:
                    report["notes_conflict"] = str(cand)
                    _logger().warning("笔记合并失败，两份文件都保留：%s", cand)
                    continue
            else:
                notes_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cand, notes_dest)
                report["notes"] = str(notes_dest)
            try:
                cand.unlink()
                report["removed"].append(str(cand))
            except Exception:
                pass
            break
        except Exception as exc:
            _logger().warning("迁移笔记失败（保留原文件）：%s：%s", cand, exc)
            continue

    try:
        ws.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return report


class Config:
    """带默认值的配置对象，支持 obj["key"] 与 obj.key 两种访问方式。"""

    def __init__(self, path: Path = CONFIG_PATH):
        self.path = Path(path)
        self._data = dict(DEFAULTS)
        self.load()

    # ------------------------------------------------------------------ io
    def load(self) -> None:
        data: dict = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        self._data = {**DEFAULTS, **data}
        # Key 只有一个来源：设置页保存进 config.json 的 api_key。2026-11-21 起不再
        # 自动发现 —— 既不读环境变量，也不翻本机其它工具的配置文件。
        # 2026-12-21：截图默认快捷键从 ctrl+alt+z 改为 F1。只迁移「从未迁移过
        # 且值仍是旧默认」的配置；用户自定义的快捷键保持不变。标记随后落盘
        # （任何一次 save 都会写），用户以后主动改回 ctrl+alt+z 也不会被再次覆盖。
        saved_raw = str(self._data.get("hotkey", "") or "")
        saved_hotkey = saved_raw.strip().lower()
        migrated = False
        if not saved_hotkey:
            self._data["hotkey"] = "f1"
        elif not bool(self._data.get("hotkey_f1_migrated", False)) \
                and self._is_legacy_screenshot_hotkey(saved_hotkey):
            self._data["hotkey"] = "f1"
            migrated = True
        self._data["hotkey_f1_migrated"] = True

        # 2026-12-22：剪贴板贴图默认从 F2 改为 F4；实时字幕仍为 F3。
        # 只迁移尚未迁移、仍是旧默认的贴图键，保留自定义值。目标键 F4 已被其它
        # 功能占用时保留旧默认 F2，避免制造新的双绑定。迁移后立刻写盘。
        raw_pin = data.get("pin_hotkey") if "pin_hotkey" in data else ""
        pin = str(raw_pin or "").strip().lower().replace(" ", "")
        occupied = {
            str(self._data.get(key) or "").strip().lower().replace(" ", "")
            for key in ("hotkey", "translate_hotkey", "subtitle_hotkey")
        }
        pin_marker_missing = not bool(self._data.get("pin_f4_migrated", False))
        pin_changed = False
        if pin_marker_missing and pin in ("", "f2"):
            target = "f2" if "f4" in occupied else DEFAULTS["pin_hotkey"]
            if self._data.get("pin_hotkey") != target:
                self._data["pin_hotkey"] = target
                pin_changed = True
        self._data["pin_f4_migrated"] = True
        # 显式空串也给确定值（设置页/热键注册处的回落不再兜底）。
        if not str(self._data.get("pin_hotkey") or "").strip():
            target = "f2" if "f4" in occupied else DEFAULTS["pin_hotkey"]
            if self._data.get("pin_hotkey") != target:
                self._data["pin_hotkey"] = target
                pin_changed = True
        if not str(self._data.get("subtitle_hotkey") or "").strip():
            target = DEFAULTS["subtitle_hotkey"]
            if self._data.get("subtitle_hotkey") != target:
                self._data["subtitle_hotkey"] = target
                pin_changed = True
        if migrated or pin_changed or (pin_marker_missing and self.path.exists()):
            # 旧默认迁移后立刻写盘，别等退出时才落盘（进程被强杀会丢标记）。
            self.save()

    @staticmethod
    def _is_legacy_screenshot_hotkey(raw: str) -> bool:
        """旧默认 Ctrl+Alt+Z 的各种写法（空格 / 大小写 / 用 - 分隔）都认。"""
        text = str(raw or "").strip().lower().replace(" ", "")
        if not text:
            return False
        parts = [part for part in (text.split("+") if "+" in text else re.split(r"-", text)) if part]
        aliases = {"control": "ctrl", "ctl": "ctrl", "option": "alt", "cmd": "win", "meta": "win"}
        modifiers: set[str] = set()
        keys: list[str] = []
        for part in parts:
            part = aliases.get(part, part)
            if part in ("ctrl", "alt", "shift", "win"):
                modifiers.add(part)
            else:
                keys.append(part)
        return modifiers == {"ctrl", "alt"} and keys == ["z"]

    def save(self) -> bool:
        """落盘。返回是否**真的写成功** —— 调用方要据此提示用户。

        旧实现 `except Exception: pass`：写不进去（磁盘满/被安全软件锁住/权限）时
        既不报错也不返回，调用方只能无条件显示"设置已保存"，用户下次启动才发现改动没了。
        """
        payload = {k: self._data[k] for k in DEFAULTS if k in self._data}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except Exception as exc:
            try:
                from .utils import logger

                logger.warning("配置写入失败（改动只在内存里，重启会丢）：%s", exc)
            except Exception:
                pass
            return False

    # --------------------------------------------------------------- access
    def __getitem__(self, key):
        return self._data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key, value) -> None:
        self._data[key] = value

    def get(self, key, default=None):
        return self._data.get(key, DEFAULTS.get(key, default))

    def update(self, values: dict) -> None:
        self._data.update(values)

    def as_dict(self) -> dict:
        return dict(self._data)

    # ------------------------------------------------------------ 工作空间
    def set_workspace(self, path: str) -> dict:
        """改工作空间：记下旧值（供迁移用），存盘，然后把记录/笔记搬过去。

        返回 migrate_outputs() 的动作报告。
        """
        old_dir = workspace_dir(self)
        self._data["workspace"] = str(path or "").strip()
        new_dir = workspace_dir(self)
        # 只有真的换了目录才留旧值 —— 迁移函数靠它找到上一份数据
        self._data["workspace_prev"] = "" if new_dir == old_dir else str(old_dir)
        if new_dir != old_dir:
            _remember_workspace(self, old_dir)
        self.save()
        return migrate_outputs(self)

    @property
    def workspace(self) -> Path:
        return workspace_dir(self)

    @property
    def history_file(self) -> Path:
        return history_path(self)

    @property
    def notes_file(self) -> Path:
        return resolved_notes_path(self)

    # -------------------------------------------------------------- helpers
    @property
    def has_key(self) -> bool:
        return bool(str(self.get("api_key", "")).strip())

    def masked_key(self) -> str:
        key = str(self.get("api_key", "")).strip()
        if len(key) <= 10:
            return key
        return f"{key[:7]}……{key[-4:]}"


def migrate_legacy_data_dir() -> list[str]:
    """把旧版本写在**程序目录** `<程序>\\data` 里的数据搬到当前数据目录。

    为什么必须搬：旧版本在 %LOCALAPPDATA% 不可写时会回落到程序目录，而程序目录是要
    打包分发、拷来拷去的 —— 那里可能有 API Key（`config.json`）、用户划过的原文
    （`select-tools.log` / `trace.log`）、发给 dsh 的对话（`chat-outbox/`）。

    策略：
      · `config.json` 是密钥文件：**搬完就删源文件**（拷贝成功才删），
        绝不让它留在会被打包的目录里；
      · 其余文件只补到新数据目录（不覆盖已有的），源文件保留 ——
        由 `tools/portable_check.py` 报出来，交给人决定要不要清。
    返回动作说明（供日志/排查）。
    """
    actions: list[str] = []
    legacy = ROOT / "data"
    try:
        if not legacy.exists() or legacy.resolve() == DATA_DIR.resolve():
            return actions
    except Exception:
        return actions

    source_config = legacy / "config.json"
    if source_config.exists():
        try:
            legacy_doc = json.loads(source_config.read_text(encoding="utf-8"))
            if not isinstance(legacy_doc, dict):
                legacy_doc = {}
        except Exception:
            legacy_doc = {}
        try:
            current_doc = (json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                           if CONFIG_PATH.exists() else {})
            if not isinstance(current_doc, dict):
                current_doc = {}
        except Exception:
            current_doc = {}
        # 目标缺失、或目标里没有 Key 而旧文件里有：先把旧配置里"缺失/为空"的项补过去
        migration_failed = False
        if (not CONFIG_PATH.exists()) or (legacy_doc.get("api_key") and not current_doc.get("api_key")):
            merged = {**legacy_doc, **{k: v for k, v in current_doc.items() if v not in ("", None)}}
            try:
                CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
                CONFIG_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
                actions.append(f"迁移配置：{source_config} -> {CONFIG_PATH}")
            except Exception as exc:
                migration_failed = True
                actions.append(f"迁移配置失败（保留原文件）：{exc}")
        # 仅在迁移未失败时才删程序目录副本：写盘失败绝不删除原 config.json（避免丢失 API Key）。
        if not migration_failed:
            try:
                source_config.unlink()
                actions.append(f"已删除程序目录里的配置副本（内含 API Key）：{source_config}")
            except Exception as exc:
                actions.append(
                    f"程序目录里的配置副本删不掉，请手动删除（内含 API Key）：{source_config}：{exc}")

    for name in ("history.jsonl", "select-tools.log", "trace.log"):
        source, target = legacy / name, DATA_DIR / name
        try:
            if source.exists() and not target.exists():
                shutil.copy2(source, target)
                actions.append(f"迁移 {name}：{source} -> {target}")
        except Exception:
            continue
    return actions


# 先把旧版本留在程序目录里的数据搬出来（尤其是含 API Key 的 config.json），
# 再构造全局 CONFIG —— 顺序不能反，否则会读到空配置。
LEGACY_MIGRATION = migrate_legacy_data_dir()

CONFIG = Config()
