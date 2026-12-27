# dsh-select-tools · DSH Desktop 划词工具 + 日历 · 待办 · 收藏

**一个插件，两半功能：**

1. **划词工具**（Python + PySide6 常驻进程）：屏幕右沿的悬浮球、划词工具栏、截图翻译、
   截图标注 / 桌面贴图 / GIF 录制、润色 / 记录 / 对话 / 联系大肥鱼、划词笔记、桌面小组件；
2. **日历 · 待办 · 收藏**：dsh 侧栏的一个面板（CalDAV 行程 + WebDAV 双向同步的待办与
   收藏），外加四个 agent 工具；「联系人生日」日历里的事件可以直接改对应联系人资料。

dsh 启动时插件把 Python 进程拉起来，退出时收掉；**没有自己的托盘/任务栏图标**，
入口是悬浮球、dsh 里的 `/select-tools` 命令与侧栏面板。

> **2026-12-01 合并**：原来的 `dsh-personal-hub` 插件整包并入本插件（代码在 `lib/hub/`）。
> 现在只有一个插件、一个目录、一份配置、一条日志、一套路由（`/api/select-tools/*`），
> Python 侧也不再探测"另一个插件装没装"。
> 数据文件名沿用旧名（`$DSH_HOME/dsh-personal-hub.json`、`dsh-hub-cache`、
> `dsh-personal-hub-webdav.json`、`dsh-caldav-calendar.json`）—— 以保持与移动端同步客户端和既有安装的存储兼容。

---

## 一、组成

| 部分 | 路径 | 说明 |
| --- | --- | --- |
| Host 半边 | `index.mjs` + `lib/*.js` | 运行在 dsh 的节点侧插件宿主进程：拉起/守护 Python、转发命令、投递会话、刷新界面、注册路由与工具 |
| 日历 · 待办 · 收藏 | `lib/hub/*.mjs` | 同一个插件里的 hub 模块（`applyHub`）：CalDAV、生日本人（CardDAV）、WebDAV 双向同步、面板路由、四个工具 |
| 开机自启 | `lib/autostart.js` + `lib/autostart-guard.ps1` | 设置页「开机自启动 dsh」的落点：读写 `HKCU\...\Run`、渲染守卫脚本、判定插件启用状态 |
| Client 半边 | `lib/client.js` | **浏览器里跑的模块**（`dsh.client` + `exports["./client"]`）：侧栏面板 UI + 「刷新 DSH 界面」轮询 |
| 划词工具本体 | `app/` | Python + PySide6 常驻进程（`app/run.py`），见 [app/README.md](app/README.md) |
| Bundle 声明 | `cordis.patch.yml` | loader 的 insert 条目 + 全部配置项 |
| 自测（宿主） | `tools/selftest.mjs` | 133 项：配置解析 / 文件通道 / 会话投递 / dsh 气泡投影 / 刷新界面 / 进程托管 / hub 路由与工具接线（零依赖） |
| 自测（自启） | `tools/autostart-selftest.mjs` | 57 项：隔离 DSH_HOME + 独有 Run 项名 + 假 exe |
| 自测（hub） | `tools/hub-selftest*.mjs` | 待办/收藏文件解析、内存 WebDAV 双向同步、假 CalDAV（令牌/增量/降级/断网）、生日事件 → 联系人（vCard 读写、属性保留、忌日分支）、面板新建 / 删除 / 列表 / 编辑联系人 |

**关于 Host 半边跑在哪**：它不是 Electron 主进程（2026-10-08 实测 `process.type` 为空、
拿不到 `BrowserWindow`）。所以"操作窗口 / 重载界面"必须走 **client 半边**，这也是本插件
带 client 半边的原因。

## 二、安装 / 卸载

**前置条件**：Windows 环境、Node.js 20+、Python 3（`pythonw` 在 `PATH` 中，或在 `cordis.patch.yml` 指定 `pythonPath`）。划词工具本体随包分发，需先安装 Python 依赖：

```powershell
pip install PySide6 requests Pillow numpy soundcard
# Pillow：截图「录制 GIF」的编码依赖；不录 GIF 时缺了也不影响其它功能
# numpy / soundcard：实时翻译字幕（F3）的系统声回环 + 麦克风采集依赖
# 可选：如需划词「朗读」使用 Edge 在线语音（免 API Key）
pip install edge-tts
```

**方式一：从 npm 安装（推荐）**

- **桌面版（desktop profile）**：desktop profile 由 Electron 应用独占管理，命令行 `dsh plugin --profile desktop` 会被拒绝。可在 DSH 插件页直接安装 `dsh-select-tools`，或在 DSH 中通过插件管理器执行：

  ```text
  plugin_manager(action="install_bundle", target="dsh-select-tools")
  ```

- **非桌面 profile（命令行）**：

  ```bash
  dsh plugin --profile <name> add dsh-select-tools
  ```

如需指定版本，写成 `dsh-select-tools@<版本>` 即可。安装会同时做两件事（缺一不可）：把包加进目标 profile（如 `~/.dsh/profiles/desktop/package.json`）的 `dependencies`，并把 `dsh-select-tools` 加进 `dsh.profile.bundles`。安装完成后重启 DSH。

**方式二：本地源码安装（开发调试）**

```bash
git clone https://github.com/songzijiang/dsh-select-tools.git
```

在 DSH 桌面版中执行（非桌面 profile 可用 `dsh plugin --profile <name> add link:<克隆目录的绝对路径>`）：

```text
plugin_manager(action="install_bundle", target="link:<克隆目录的绝对路径>")
```

装好后 profile 里能看到：

```
include:dsh-select-tools   moduleName=dsh-select-tools   enabled=true   fiberPhase=active
```

卸载：`plugin_manager(action="set_plugin", target="include:dsh-select-tools", enabled=false)`，
需要时再把依赖与 bundles 项移除。

> **改了插件代码之后**：当前 dsh 进程不会重新求值 link 插件的模块（Node ESM/包解析缓存），
> `set_plugin` 关开也只重复用同一份模块。改 `index.mjs`/`lib/*.js`/`lib/hub/*` 后要
> **重启 DSH（或让 host 重新加载 profile）** 才生效；只改 `cordis.patch.yml` 的 `config`
> 则立即生效（`patchReload: live`）。`lib/client.js` 是启动时组装进客户端模块图的，
> 同样要重启。

### 从「两个插件」升级过来的步骤（2026-12-01 合并）

合并前是 `dsh-select-tools` + `dsh-personal-hub` 两个包。新包里已经包含后者全部代码，
所以升级要做的是**把旧包摘掉**，否则两个 hub 会同时注册同名工具、各跑一套同步：

1. 在 dsh 的插件管理里移除（或停用）`dsh-personal-hub`；
2. **重启 DSH** —— 合并后的 `dsh-select-tools` 才会加载新的宿主代码与 client 半边；
3. 确认侧栏「日历 · 待办 · 收藏」在、`/select-tools` 正常、四个 hub 工具都在之后，
   再删掉工作区里的 `plugins/dsh-personal-hub` 目录。

配置与凭据不用重新填：数据文件仍叫 `$DSH_HOME/dsh-personal-hub.json`、
`dsh-personal-hub-webdav.json`、`dsh-caldav-calendar.json`，缓存仍是 `$DSH_HOME/dsh-hub-cache`。


## 三、配置

全部写在 `cordis.patch.yml` 的 `config:` 里（改完即时生效）：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `true` | 总开关：`false` = 不拉起划词工具，也不启用日历·待办·收藏（连同侧栏入口） |
| `appDir` | 插件目录下的 `app/` | 划词工具本体（`run.py` 所在目录） |
| `pythonPath` | `pythonw`（走 PATH） | 找不到时回退 `ctx.subprocess.resolveExecutable()`；需要时填绝对路径覆盖 |
| `workspace` | 推导（见下） | 划词记录 / 笔记 / 「联系大肥鱼」对话的落点；以 `SELECT_TOOLS_WORKSPACE` 注入 Python。**默认推导规则**：插件附近已存在的 `dsh-select-chat` > `~/.dsh-select-tool-chat`；与 `app/src/config.py` 的 `default_workspace_dir()` 一致 |
| `workspaceTitle` | `大肥鱼划词` | 首次登记侧栏分组时的标题（用户改过就不覆盖） |
| `restartDelayMs` / `maxRestarts` / `pollIntervalMs` | `3000` / `20` / `2000` | 重启退避基数、放弃守护前的最大重启次数、Python→插件请求目录的轮询间隔（下限 500） |
| `serverUrl` / `username` | 空 | CalDAV 服务地址与用户名（面板设置优先，这里只是首次默认；避免把私有地址随包分发）。「联系人生日」反查联系人复用同一套账号 |
| `backend` | `webdav` | 待办与收藏的存储后端：`webdav`（云同步）或 `obsidian`（本机 vault） |
| `webdavRemoteDir` | `daily` | 云端同步目录 |
| `todoFile` / `favoritesDir` | `收件箱.md` / `收藏` | 相对存储根目录的待办文件与收藏子目录（与手机端同名才能写进同一份） |

`dataDir` / `logFile` 留空即用默认（`%LOCALAPPDATA%\SelectTools`；日志 `~/.dsh/dsh-select-tools.log`）。

**凭据不写在这里**（配置层会被其它插件与升级共用）：
日历密码 `$DSH_HOME/dsh-caldav-calendar.json`，WebDAV 密码 `$DSH_HOME/dsh-personal-hub-webdav.json`，
都在面板 / 设置页里填。

> **本地凭据安全提示**：`dsh-caldav-calendar.json`、`dsh-personal-hub-webdav.json` 以及划词工具的 `%LOCALAPPDATA%\SelectTools\config.json`（含模型 `api_key`）均以明文保存在本机目录中。Windows 下 Node 的 `mode: 0o600` 不会生效，访问边界依赖当前用户目录的 NTFS ACL，请**不要**将 `$DSH_HOME` 或 `%LOCALAPPDATA%\SelectTools` 纳入云盘同步目录，也不要打包分享这些目录。

**`SELECT_TOOLS_DATA_DIR` 是两边锚定同一数据目录的关键**：插件按同样的候选顺序
（`%LOCALAPPDATA%` → `%APPDATA%` → `~/.selecttools` → `%TEMP%`）算出目录后注入给 Python，
Python 侧优先采用它 —— 否则插件写的命令与 Python 轮询的目录会不是同一个。

## 四、怎么用

* **划词**：照旧拖选文字 → 工具栏（打开链接 / 翻译 / 朗读 / 润色 / 记录 / 对话 / 联系大肥鱼 / 复制 / LaTeX / MD）。
  「打开链接」只在**整段选中就是一个网址**时出现（`src/urls.py` 判定）。
  **「朗读」**（2026-12-10）把原文念出来：工具栏「翻译」后面一键念，翻译结果窗「原文：…」右侧也有 🔊；
  念的时候变「停止 / ⏹」再点即停，关窗自动停。
  2026-12-11 起引擎三选一（设置页「朗读 → 引擎」，**默认本机 SAPI**）：**本机 SAPI**（离线，0.1 秒出声，
  音质一般）、**Edge**（音质最好，18 种语言，免费但要联网走代理，首次首字 3~4 秒）、
  **DeepSeek**（`/v1/tools/tts`，国内直连，首次首字约 2 秒，按字符计费，stella / tide 两个音色）。
  合成结果按「文本 + 引擎 + 音色」缓存一天，重复朗读约 0.1 秒出声。
  **翻译默认自动判断方向**（2026-11-19，划词与截图翻译同一套规则）：原文主体是中文就译成
  英文，其它都译成中文；设置页「划词与显示」里可关掉。**润色保持原文语言**。
  **查词学习模式**（2026-12-11）：选中是单词或短语时，翻译结果给译文 + 词性 + 原形 + 音标 +
  同义词 + 辨析 + 例句，并自动收录进**单词本**（`<工作空间>/wordbook.json`，**按词典原形收录**：
  running / runs / ran 都归到 run，同词累加查询次数、另记选中形式）；设置 → 单词本里可导出
  按次数排序的背诵用 Markdown。
* **截图增强**（2026-12-21，0.9.2）：默认截图快捷键改为 **F1**（可单独按；设置页仍可改，
  旧配置里仍是旧默认 `ctrl+alt+z` 的会一次性迁移为 F1，用户自定义的其它快捷键不变）。
  **选好区域（拖动 / 单击窗口 / `Ctrl+A` 全屏）后不弹任何窗口**：整屏保持冻结，选区直接变成
  标注画布，类 Snipaste 的操作方式 —— 三行工具栏贴在选区下方（下方放不下翻到上方；上下都放不下
  则收在屏幕内、选区底部）；原有划词工具栏保持不变。
  - **第一行**：截图翻译、仅取文字、记录、发给 DSH（对带标注的合成图执行）、小图钉（钉在桌面）、保存。
  - **第二行**：选择、矩形、椭圆、箭头、画笔、荧光笔、文字、马赛克、序号。默认选中「选择」。
  - **第三行**：7 色板、线宽步进器（− / 数字 / +，选文字工具时标「字号」，1–24）、撤销 / 重做、录制 GIF。
    **「复制」「关闭」不再做按钮**：复制用 `Ctrl+C` / `Enter` / 双击画面，取消用 `Esc` / 右键。
    已去掉「截图划词 / 截图操作」说明文字；三行用自然宽度 + 行内距拉平（实测 483 / 487 / 487px），
    窄屏按按钮流式折行、不裁切。**「截图翻译」不再主高亮；只有「保存」和当前选中的标注工具是蓝色
    主按钮。** 所有按钮与步进器不抢键盘焦点。
  - **直接标注**：选完即可在冻结画面上拖拽绘制；文字是选区上的内联输入框（`Enter` 确认 / `Esc` 只取消
    这次文字）。**文字提交后不会钉死**：文字工具下单击已有文字只选中（画布虚线框，不进导出图），
    再点一次或双击才打开改字框；按住文字可拖动；选中时第三行标签变成「字号」，改它即改这条文字大小，
    色板也能直接改它的颜色；`Delete` 可删掉选中的文字。改字 / 拖动 / 改字号改色 / 清空删除都能
    `Ctrl+Z` / `Ctrl+Y` 撤销重做。颜色、线宽、马赛克等与旧标注编辑器同一套画布。
  - **导出与关闭**：`Ctrl+C` / `Enter` 或在画面上**双击** = 复制带标注的图并关闭；`Ctrl+S` 保存；
    `Esc` 或右键放弃本次截图。在选区外单击不丢标注，拖出新区域则重新框选。点「截图翻译 / 仅取文字 /
    记录 / 发给 DSH / 保存 / 小图钉」或按 `Ctrl+C` / `Enter` 都会先把未回车的文字一起合成进图片。
  - **自动复制**（0.9.2）：选区一确认（拖动松手 / 单击窗口 / `Ctrl+A`）就自动把选区**原图**写进
    剪贴板，不用再点「复制」；浮层与三行工具栏保持不变。之后标注并按 `Ctrl+C` / `Enter` /
    双击画面，会用带标注的合成图更新剪贴板。`config.json` 的 `screenshot_auto_copy` 默认 `true`，
    改成 `false` 可关闭自动复制。
  - **选区边框调整**：选区确认后（含已进入内联标注）拖动四边 / 四角即可调整裁剪范围，光标会变成
    对应方向的缩放箭头；已有标注按屏幕原位保留，撤销 / 重做历史一起平移，最小 12×12 且始终夹在
    屏幕内。松手后用新裁剪原图刷新自动复制。**默认「选择」工具下，点在标注以外的空白处按住拖动
    会平移整个选区框**（宽高不变、光标变成四向移动箭头）：底图按新位置裁剪，已有标注按屏幕原位
    保留，撤销 / 重做历史一起平移；点中已有标注则移动 / 缩放 / 改色 / 删除标注本身，单击空白只
    取消选中。**任何标注工具下双击画面都是复制图片并关闭**（序号
    工具双击会把第一下临时提交的序号无痕回滚，单击仍连续编号）。
  - **F1 始终有反应**：内联标注时再按 `F1`，先取消当前标注（未保存的作废），等旧浮层消失后重新
    进入截图；不会把旧遮罩截进新底图。
  - **钉在桌面**：默认**钉在原位**——贴图窗口沿用原选区的屏幕位置和大小，不居中、不重排。
    置顶贴图可拖动、拖四角 / 四边等比缩放、滚轮缩放；`Esc`、双击或悬停 ✕ 关闭；`Ctrl+C` 复制，
    右键可另存为 / 恢复原始大小。**单击贴图（等过系统双击间隔、不拖动）会以这张贴图为选区重新进入
    内联标注**，弹出完整的可翻译 / 仅取文字 / 记录 / 绘图 / 加文字的三行工具栏；再点「小图钉」会替换
    原贴图，其它动作不改原贴图。双击仍是关闭贴图（所以单击有一小段双击判定延迟）。
    贴图和位置存在 `%LOCALAPPDATA%\SelectTools\pins\` 与 `pins.json`，
    重启后自动恢复所有未手动关闭的贴图（只在手动关闭时删除）。
  - **录制 GIF**：在第三行点「录制 GIF」按原选区录制（录的是原桌面动态区域）。录制中选区外有 2px 红色
    外框（鼠标穿透、不进入 GIF）、旁边有录制控制条，可暂停 / 继续 / 完成 / 取消
    （`Enter` 完成、`Esc` 取消、`Space` 暂停）；默认 10fps、最长 20 秒（`config.json` 的
    `gif_fps` / `gif_max_seconds` 可调）。点下后先让浮层从 DWM 合成里消失再抓帧，避免录进遮罩 /
    工具栏；后台用 Pillow 编码成循环 GIF 存到 `captures\record-*.gif`，**完成后直接把 GIF 文件复制进
    剪贴板**（FileDrop，可直接 Ctrl+V 到聊天或文件夹）。
  - **悬停自动识别窗口**：截图浮层打开后鼠标移到任意窗口上自动高亮其可见范围；单击选中整窗并进入
    内联标注，按住拖动仍自由框选。桌面 / 任务栏 / 本工具自己的浮窗不参与候选。
  - **取色 / 全屏**：截图浮层按 `Ctrl+A` 选中整屏并直接进入内联标注；选好前按 `C` 复制光标处色值（如 `#20303F`）。
  - **多屏 / 跨屏**：浮层覆盖整个虚拟桌面，可从一块屏拖到另一块屏框选、标注、复制 / 保存 / 贴图。
    屏幕布局按 Win32 物理显示器矩形 ÷ 统一 DPR 合成（不直接信任高 DPI 下带缝的 `QScreen.geometry`），
    所以副屏画面不偏黑边；工具栏放在与选区重叠面积最大的那块屏内。
* **F4 钉剪贴板图片**：把当前剪贴板里的图片钉到桌面（居中、按屏大小自适应）；剪贴板里不是图片时提示且不新建。
  默认快捷键 `F4`，可在设置里改（配置键 `pin_hotkey`）。
* **实时翻译字幕（F3）**：按 `F3` 开始，再按一次（或点字幕窗的「停止 F3」）停止。底部居中显示半透明
  双语字幕窗：上方较小的是识别原文，下方较大的是译文（中文→英文，其它→简体中文）。顶栏可选择
  「系统声音（WASAPI 回环）」或「麦克风」输入源，运行中切换会立即用新来源重启采集；默认 `F3`
  （配置键 `subtitle_hotkey`），选择记忆在 `subtitle_source`。音频每 16kHz 单声道采集，按静音约
  0.55s 或连续 4s 切段，调用 DeepSeek `/v1/tools/asr` 识别，再用现有 chat 模型翻译；识别 / 翻译在后台
  线程做，不阻塞界面。需要已有的 DeepSeek API Key，以及 `pip install numpy soundcard`。
* **记录**（2026-11-23 顶替原来的「备注」）：点它，模型判断这段内容该进
  **待办 / 日历 / 收藏** 的哪一格（可以同时进多处，也可以都不进），然后自动写下去；
  结果窗里会显示判断依据与「已记录：待办 1 条、日历（个人）」。截图工具栏上也有
  「记录」——先 OCR 出图里的文字，再走同一条分析链。
  * 三个落点属于**本插件自己**（`lib/hub/`），与 dsh 侧栏「日历 · 待办 · 收藏」面板
    **同一份数据**。待办与收藏只有一个数据口：WebDAV 云同步的本地缓存
    `$DSH_HOME/dsh-hub-cache`（待办 `收件箱.md`、收藏 `收藏/`）；保存后不自己上传，而是往
    `$DSH_HOME/dsh-personal-hub-sync.json` 写一条同步请求，由 host 半边按面板的
    「写操作上传延迟」（默认 30 秒）排队推送 —— 与在面板里改待办/收藏走同一条三方合并 +
    防抖路径。存储后端选了本机 Obsidian vault 时直接读写 vault、不发同步请求。
    实现在 `app/src/hub.py`。
  * 配置只有一个来源：面板保存的 `$DSH_HOME/dsh-personal-hub.json`，缺项用内置默认值；
    设置页里只剩「分析完直接写入」开关与「检测落点」。
* **待办 / 日历 / 收藏 快速入口**（2026-11-23）：悬浮球面板标题栏的「待办 · 日程」按钮。
  打开一个浮窗，**左边清单、右边内容**：待办读任务文件并**只列未完成的任务**，
  左侧已经把任务渲染成清单，所以右侧不再重复渲染，打开就是整份文件源码的**编辑态**
  （2026-12-15 用户要求；保存 / 取消都在编辑态，取消会重新读回文件原文）。
  日历显示选中事件的详情、收藏按修改时间列最近的 md 并在右侧渲染正文（Markdown、图片、
  表格、任务勾选、双链都渲染）。待办页顶部有「添加待办，回车保存」输入框，**新加的待办插到
  列表最上方**（文件里落在第一条任务之前，2026-12-10 用户要求）；收藏仍可在右侧
  「编辑 → 保存」（保存期文件被别处改过会拒绝覆盖）。窗口开着时每 2 秒比对
  文件签名，内容真的变了才重排，不闪。命令行也能开：`/select-tools todo|calendar|favorite|hub`。
* **桌面小组件**（2026-12-01）：桌面右上角常驻一张 288px 宽的窄卡片 —— 上半是日程（近 7 天），
  下半是**待办 / 收藏 两页**（点小标题切换，标题带条数；待办能直接勾，也能在列表下的输入行
  里回车新增，**新增的插到最上方**，写回与面板同一条路径；待办全部渲染在带最大高度的
  可滚动列表里，超过 7 行可滚轮查看，卡片高度跟着内容走；卡片底边中央的抓手可上下拖改高，
  双击恢复自动高度，高度记忆）。无边框、可拖动、位置记忆，右键
  可切「总在最前」、打开完整面板、收起。显示时每 10 分钟刷新一次，隐藏时不跑。
  点 ↻ 是手动刷新：待办 / 收藏会先请插件拉一次云端再显示（小组件没有令牌，走 `$DSH_HOME`
  的同步请求文件；8 秒超时退回本地缓存），日历本来就每次直连 CalDAV。小组件与侧栏面板
  双向即时同步：任一边新增 / 勾选，另一边 2–3 秒内跟上。
  入口：悬浮球右键菜单的「桌面小组件」。
* **对话**：工具栏上的「对话」在**悬浮球**里**新开一条对话**（2026-11-11 起：每次新开，
  不接着上一次的窗口继续；旧对话进历史，默认保留最近 10 条，点「历史」可切回去）。
  走本机「对话模型」—— **这条路径不发 dsh**。
* **弹窗可以拖动**：翻译/润色等结果浮窗、悬浮球对话面板、待办·日历·收藏浮窗都没有
  标题栏，但按住标题、说明文字或四周空白就能拖。
* **联系大肥鱼**：弹输入框、把内容发给 dsh（在划词工作区里新建一条会话）。悬浮球面板上的
  同名按钮、复制弹窗（文件/图片）与截图工具栏上的同名按钮走同一条链路。
* **悬浮球**：屏幕边上的小圆球，单击展开对话面板。三种状态（闲置 / 思考·干等 /
  思考·在干活）各带动作池，悬停兴奋（挥手↔蹦跳），完成/失败演一次情绪动作。
  设置页里**没有**球的显隐开关：球跟着划词工具进程常驻，进程在球就在。
* **靠边收起**（2026-12-01）：球拖到屏幕左/右边缘、**球体真的碰到边**松手就**吸附贴边并
  收起成一条贴着边缘的竖条**（8×48，品牌色圆角、中间一道白色抓手；2026-12-02 起判定按
  球体轮廓，靠近但没碰到不会吸走）；鼠标移到条上（或附近 10px 内）就用
  190ms 动画展开成整球，离开再动画收回，单击照常打开面板。收起态的位置记忆存的是展开态
  坐标 + "上次收在哪一边"（`ball_dock_side`），所以只有你真的收起过才会在下次启动以条的
  形态出现，单纯贴边不收起；换屏/改分辨率会夹回屏幕内。右键菜单里的「靠边收起」（默认勾选）
  可以整体关掉。收起成条时球不在画面上，球旁边的提示气泡与 dsh 状态气泡都**不冒**
  （状态留着，鼠标移上来展开回球时再画回来；2026-12-09 用户要求）。
* **刷新 DSH 界面**：悬浮球右键菜单 →「刷新 DSH 界面」—— 宿主置一个"待刷新"标记，
  client 半边在 1 秒内轮询到并 `location.reload()`。**只重载界面，不重启 dsh**。
* **重启划词工具**：悬浮球右键菜单 →「重启划词工具」—— 走 IPC 请插件的 supervisor
  先停旧进程再拉起（约 2~5 秒后球自己回来，不影响 dsh 的会话与任务）。
* **截图翻译**：全局快捷键默认 `F1`；翻译选中文字默认 `Ctrl+Alt+T`。
  选好区域后整屏保持冻结、直接在选区上标注，不另开编辑窗口；三行工具栏依次是
  「截图翻译 / 仅取文字 / 记录 / 发给 DSH / 撤销重做 / 保存」、八个标注工具、「色板 / 字号 / 钉在桌面 /
  录制 GIF」。用「截图翻译 / 仅取文字」出结果，或 `Ctrl+C` / `Enter` / **在画面上双击**把带标注的
  图写进剪贴板；内联标注时再按 `F1` 会取消旧标注并重新截图。Esc 取消由全局键盘钩子兜底：选区阶段
  和标注阶段（即使浮层没抢到键盘焦点）按 Esc 都能退出；`F1` 在选区或标注阶段再按也都会取消当前并
  重新开始。
* **命令入口**（在 dsh 输入框里）：

  ```
  /select-tools                 # 状态（运行中 + pid + 心跳年龄 + 记录数）
  /select-tools screenshot      # 触发截图翻译
  /select-tools translate       # 翻译当前选中文字
  /select-tools records         # 打开划词记录窗口
  /select-tools hub             # 打开「待办 · 日历 · 收藏」快速入口
  /select-tools todo|calendar|favorite   # 上面的对应选项卡
  /select-tools notes           # 打开 Markdown 笔记
  /select-tools settings        # 打开设置窗口
  /select-tools restart         # 重启常驻进程（改过 Python 代码后用）
  /select-tools quit            # 退出常驻进程（dsh 下次启动会再拉起）
  /select-tools autostart on|off|status  # 开机自启动（正式入口是设置页开关）
  ```

### 侧栏「日历 · 待办 · 收藏」面板

* **日历**：CalDAV 账号的行程（月视图 / 列表、新建、编辑、删除）。设置页分「CalDAV 账号 /
  待办与收藏 / 同步与缓存」三区；服务地址、用户名、密码在「CalDAV 账号」里改，换地址先验证
  再落盘，连不上自动回滚。密码按服务地址分别保存在本机：改到新地址不会删除原地址的密码，
  切回原地址会自动恢复；同源改地址可留空沿用当前密码，跨源必须重新输入（不会把旧地址的
  密码发给新服务器）。只读日历标
  `readOnly`。网络不可达 / 超时 / 5xx 时回退本机缓存（`$DSH_HOME/dsh-caldav-calendar-cache.json`），
  返回里带 `source: "cache"` 与 `sync.failedAtIso`；写操作不会离线提交。
  **「联系人生日」日历**（Nextcloud 由通讯录生成）里的事件只读，但点开后会按事件 UID 反查到
  对应联系人，显示姓名与生日，并给「编辑联系人资料」：改姓名 / 生日（或忌日、纪念日）/ 电话 /
  邮箱 / 备注，保存直接写回 CardDAV 的 vCard，日历随即刷新。工具栏「+ 联系人」可以直接新建
  联系人（姓名必填，生日 / 电话 / 邮箱 / 备注可选；有多个可写地址簿时可以选）；「编辑联系人资料」
  底部有「删除联系人」，二次确认后删除 vCard（带 etag，别人刚改过会被 412 挡下）。找不到联系人
  （已删除或共享通讯录）时只提示，不报错；生日清空会被拒绝（那会让联系人从日历里消失）。
* **联系人**：第三个选项卡列出账号下所有 CardDAV 地址簿的联系人，按姓名排序，支持按姓名 /
  电话 / 邮箱搜索；点一行改姓名 / 生日 / 电话 / 邮箱 / 备注（整份写回 vCard，PHOTO 等扩展
  属性保留），顶部「+ 联系人」新建，编辑弹窗里可删除。生日用日期选择器，可选「只记月日」；
  这里允许清空生日——清空后联系人会从「联系人生日」日历消失，弹窗里有提示；只读地址簿不给
  写入入口。
* **待办**：云同步目录里的一个 markdown 待办文件（默认 `收件箱.md`，与手机端同名）。删除点一次
  变「确认删除」，再点才删，3 秒不点自动收回。
* **收藏**：云同步目录下的收藏子目录（默认 `收藏/`），详情默认 Markdown 预览，
  `![[assets/x.png]]` 图片直接显示，可切到编辑。搜索输入即过滤（300ms 防抖）；删除同样是行内
  二次确认。
* **双向同步**：云端为准 + 本地缓存（`$DSH_HOME/dsh-hub-cache`）；读前拉远端；写完先 GET
  云端最新版本，三方比较后再推，不盲推覆盖；两边同时改时先按行三方合并（git diff3 思路），
  同一段真冲突才保留「本地冲突」副本，面板里可以并排对照处理。
* **没配云端也能用**：WebDAV 地址 / 用户名 / 密码没填全时，待办与收藏照常读写本地缓存
  （`$DSH_HOME/dsh-hub-cache`），只是不推云端、不发任何请求；配好之后下一轮同步把这些改动
  一起推上去。面板徽章显示「仅本机 · 未配置云同步」。
* **写操作防抖**：保存后推迟上传，连续勾选/编辑只在停手后同步一次；延迟可在设置里选
  1 / 5 / 10 / 30 秒 / 1 分钟（默认 30 秒），手动同步会立即推送排队中的改动。
  划词工具的「记录」写完后也走这条路径（它写同步请求文件，host 每秒拾起）。
* **基础版本快照** `.dsh-hub-base/`、**同步令牌** `.dsh-hub-token.json`：供三方合并与增量
  拉取用，点开头不参与同步。
* 也可以切回本机 Obsidian vault（旧配置与旧文件仍然可用）。
* **工具**：`caldav_calendar`（含 `action=refresh`）、`hub_todo`、`hub_favorites`、`hub_storage`。

## 五、工作机制

```
DSH 界面（web UI，Electron 窗口 / 浏览器）
└── client 半边 lib/client.js（dsh.client, platform=web, immediately）
    ├─ 每 1s 轮询 GET /api/select-tools/reload-watch → { pending }
    │     └─ pending=true → location.reload()        ← 「刷新 DSH」真正发生的地方
    └─ 侧栏面板 / 主区域面板 ── POST /api/select-tools/hub（同源 JSON，按 domain 分发）
                 ▲
                 │ 同源路由（ctx.webServer.register，loopback + 每进程随机令牌）
dsh 节点侧插件宿主进程（**不是 Electron 主进程**）
└── dsh-select-tools 插件 (Host 半边, index.mjs)
    ├─ ctx.subprocess.spawn(pythonw run.py --managed-by-dsh)   ← 拉起 + 守护 + 退出回收
    ├─ ctx.interval 轮询 <DATA_DIR>/ipc/to-plugin/              ← Python 的请求
    │   ├─ ctx.sessionController.create({workspaceId}) + prompt(...)  ← 进程内投递会话
    │   └─ markPending()                                        ← 「刷新 DSH」登记标记
    ├─ ctx.on('session/event' / 'agent/assistant-stream')       ← DSH 对话状态（lib/dsh-activity.js）
    │   └─ 投影成场景 → 写 <DATA_DIR>/ipc/cmds/*ball-bubble.json ← 球旁边同步冒一句
    ├─ /select-tools 命令 → 写 <DATA_DIR>/ipc/cmds/*.json       ← Python 每 300ms 轮询执行
    └─ applyHub（lib/hub/host.mjs）                             ← 日历 · 待办 · 收藏
        ├─ CalDAV：发现 / 列表 / 读写（lib/hub/caldav.mjs、ical.mjs、cache.mjs）
        ├─ 生日本人：生日事件 → 联系人（lib/hub/carddav.mjs、vcard.mjs）
        ├─ WebDAV 双向同步：三方合并 + 冲突副本 + 防抖推送（sync.mjs、merge3.mjs、webdav.mjs）
        └─ 每秒拾起 $DSH_HOME/dsh-personal-hub-sync.json（划词工具留下的同步请求）
```

* **进程**：用 `ctx.subprocess`（不是裸 `node:child_process`）—— 它做进程树级回收；
  插件在 `ctx.effect` 的 teardown 里显式 `terminate()` + `waitForExit()`，否则热重载会留下
  孤儿 pythonw。
* **刷新界面为什么绕这么远**：宿主既没有窗口对象也碰不到页面，只能置标记让页面自己刷新。
  标记是**读后即清 + 30s 过期**：一次点击只刷一次。
* **文件通道**：命令与请求都是"先写 `.tmp` 再改名"的 JSON；心跳 `host.json` 每 3s 一次，
  插件按 15s 新鲜度判断"在不在跑"（与 `app/src/ipc.py` 的常量一一对应）。
* **会话投递**：`workspaceRegistry.resolveByPath/create` 拿 `workspaceId` →
  `sessionController.create` → `sessionController.prompt({ requestId, mode:'queue', content })`。
  截图以 canonical base64 的 image 块发出。
* **对话状态 → 悬浮球气泡**：订阅官方会话事件，投影成球能显示的场景，再经文件通道投
  `ball-bubble` 命令。只在场景翻篇时投递；按会话投递、多个会话各占一条气泡；子代理会话不投；
  终态挂 2.4 秒后撤掉。
* **hub 与划词工具的分工**：Python 只读写**本地**（缓存或 vault），写完投一条同步请求；
  联网、三方合并、冲突处理、增量令牌全在 host 半边的 `lib/hub/` 里，只有一份实现。
* **已知降级**：复制文件弹窗带来的 `files` 附件，插件侧没有 agent 上下文去拿上传回执，
  因此把路径写进正文（模型自行读取）。

## 六、排障

| 现象 | 先看哪 |
| --- | --- |
| 划词不弹工具栏 | 插件是否 active；`~/.dsh/dsh-select-tools.log` 有没有"已拉起划词工具"；`%LOCALAPPDATA%\SelectTools\select-tools.log` |
| 插件没激活 | 插件日志里的报错；profile 里 `fiberPhase` 是否 `failed`；`cordis.patch.yml` 的 entry 级 `inject` 是否含 `subprocess` / `std:timer` / `webServer` / `tools` |
| 侧栏没有「日历 · 待办 · 收藏」入口 | 插件是否 active；`lib/client.js` 是否随包（`package.json` 的 `dsh.client`）；页面有没有 `__DSH_SELECT_TOOLS_TOKEN__`；日志里 `已注册路由 /api/select-tools/hub` |
| 面板里日历读不到 | 设置里「CalDAV 账号」是否验证过；日志里 `[hub]` 开头的报错；断网时会回退缓存并标 `source=cache` |
| 待办/收藏改完手机端看不到 | `$DSH_HOME/dsh-personal-hub-sync.json` 是否堆积（host 没在跑）；面板设置里的「写操作上传延迟」；`hub_storage action=sync` 手动推一次 |
| 「联系大肥鱼」没反应 | 插件日志里的"已投递到 Desktop 会话 …"或"投递失败：…"；`<DATA_DIR>/ipc/to-plugin` 是否堆积 |
| 点「刷新 DSH 界面」没反应 | ① Python 侧 `%LOCALAPPDATA%\SelectTools\trace.log`；② 插件日志有没有 `已注册刷新路由` 与 `已请求界面自行刷新`；③ **client 半边没加载**是头号嫌疑 |
| 球的靠边收起不对劲 | 右键菜单的「靠边收起」是否勾选；`<DATA_DIR>/config.json` 里的 `ball_pos` 是否在屏幕外；`/select-tools restart` 后再看 |
| 怎么确认 client 半边在跑 | 日志里 `已注册刷新路由 /api/select-tools/reload-watch`，且路由响应的 `polls` 每 1s 涨一次（polls 恒为 0 = 没加载，多半是没重启 dsh） |
| 刚改的插件代码没生效 | 「刷新 DSH 界面」不解决这件事：link 插件的 ESM 模块进程内有缓存，必须重启 DSH |
| 划词工具整个没了 | 2026-10-08 事故（Qt 事件重放导致栈溢出）两侧都已修；现场急救：`/select-tools restart` 或重启 DSH |
| 任务栏/托盘出现图标 | 不应该。旧实例可能是手工 `python run.py` 起的，`taskkill` 掉即可 |
| 改了 Python 代码不生效 | `/select-tools restart`（或重启 DSH） |

日志与数据：

| 路径 | 内容 |
| --- | --- |
| `~/.dsh/dsh-select-tools.log` | 插件日志（启动、投递结果、守护重启、`[hub]` 同步与日历） |
| `%LOCALAPPDATA%\SelectTools\select-tools.log` | 划词工具日志 |
| `%LOCALAPPDATA%\SelectTools\ipc\{cmds,to-plugin,host.json}` | 命令 / 请求 / 心跳 |
| `%LOCALAPPDATA%\SelectTools\config.json` | 划词工具配置（含 API Key / api_base / 模型，明文存本机） |
| `<workspace>\history.jsonl`、`select-tools-notes.md` | 划词记录与 Markdown 笔记 |
| `$DSH_HOME/dsh-hub-cache\收件箱.md`、`...\收藏\*.md` | 待办与收藏的本地缓存（「记录」与面板同一个数据口） |
| `$DSH_HOME/dsh-personal-hub.json` | 面板保存的存储选择（后端 / 路径 / CalDAV 地址与账号） |
| `$DSH_HOME/dsh-personal-hub-sync.json` | 划词工具 → host 的同步请求（拾起后按防抖延迟推送并删除） |
| `$DSH_HOME/dsh-personal-hub-webdav.json` | WebDAV 密码（与日历账号分开存） |
| `$DSH_HOME/dsh-caldav-calendar.json` | CalDAV 密码（按服务地址分档存 `accounts`，顶层 `password` 是当前生效账号的密码，供划词工具「记录」与生日本人复用；兼容旧的单密码结构） |
| `$DSH_HOME/dsh-caldav-calendar-cache.json` | 日历离线缓存 |

## 模型服务商

设置页「模型」区可选 **DeepSeek / GLM（智谱）/ 自定义（OpenAI 兼容）**：

- 选服务商会自动填接口地址（`https://api.deepseek.com` 或
  `https://open.bigmodel.cn/api/paas/v4`）与该服务商的常用模型；
- 「模型」与「视觉模型」下拉可编辑，能直接输入任意模型名；
- Key 只存本机 `config.json`，必须与服务商对应；切到「自定义」时在高级设置里填任意
  OpenAI 兼容的 `.../v1` 地址。
- 同一段内容的结果缓存按 `api_base + 模型` 区分，换服务商不会命中旧结果。

## 七、验证

```powershell
# 插件半边（零依赖）：用 PATH 里的 node，或 DSH 自带的那个
node plugins\dsh-select-tools\tools\selftest.mjs
node plugins\dsh-select-tools\tools\autostart-selftest.mjs
# hub 半边（内存 WebDAV / 假 CalDAV / 假 DAV，不联网）
node plugins\dsh-select-tools\tools\hub-selftest.mjs
node plugins\dsh-select-tools\tools\hub-selftest-sync.mjs
node plugins\dsh-select-tools\tools\hub-selftest-host.mjs
node plugins\dsh-select-tools\tools\hub-selftest-cal.mjs
node plugins\dsh-select-tools\tools\hub-selftest-cal-sync.mjs
node plugins\dsh-select-tools\tools\hub-selftest-cal-offline.mjs
node plugins\dsh-select-tools\tools\hub-selftest-birthday.mjs

# 划词工具半边（需要 PySide6；QT_QPA_PLATFORM=offscreen 可离屏跑）
cd plugins\dsh-select-tools\app
python tools\url_test.py              # 「打开链接」：URL 判定正反例 + 工具栏显隐
python tools\ball_test.py             # 悬浮球：常驻/展开收起/多轮对话/贴边与靠边收起/角色状态
python tools\window_drag_test.py      # 弹窗拖动 + 「对话」每次新开一条对话
python tools\settings_wheel_test.py   # 设置页滚轮
python tools\settings_layout_test.py  # 设置页布局
python tools\functional_test.py       # 工具栏/动作链路/面板/记录/截图/设置
python tools\screenshot_double_click_test.py # 旧内联操作条模式回归（auto_edit=False，56 项）
python tools\window_picker_test.py    # 截图悬停识别窗口 / 单击选窗 / 拖动 / 选完直接内联标注（31 项）
python tools\screenshot_inline_toolbar_test.py # 内联三行工具栏：布局/焦点/高DPI/多屏/标注/文字编辑拖动/导出/原位贴图/GIF（207 项）
python tools\screenshot_editor_test.py # 旧独立标注编辑器：图形/文字/马赛克/撤销重做/双击复制/导出（67 项，兼容保留）
python tools\pin_window_test.py       # 桌面贴图：延迟单击选中/拖动/等比缩放/关闭/重启恢复（39 项）
python tools\gif_recorder_test.py     # 选区 GIF 录制、外框、编码、自动复制与预览不锁文件（42 项）
python tools\screenshot_hotkey_test.py # 默认 F1 / 旧默认迁移 / 无修饰功能键 / Esc 兜底（60 项）
python tools\screenshot_features_integration_test.py # 截图功能接线：内联标注、F1 重开、Esc 兜底、贴图再编辑、F4、GIF 区域（67 项）
python tools\subtitles_test.py        # 实时翻译字幕：切段/WAV/字幕窗/来源切换/控制器桩链路（27 项）
python tools\ipc_test.py              # 文件通道协议 + 与 lib/ipc.js 的命令字双向比对
python tools\chat_test.py             # 十个按钮 + 联系大肥鱼 + 球右键「刷新 DSH 界面」
python tools\quit_stability_test.py   # 退出路径栈溢出回归
python tools\chat_dialog_test.py      # 输入框与交接文件契约
python tools\notes_test.py            # 划词笔记渲染/写入/回读/删除
python tools\hub_test.py              # 「记录」落点：解析 / 待办 / 收藏 / ICS / 存储后端
python tools\hub_editor_test.py       # 待办与收藏的窗口内编辑与保存
python tools\desk_widget_test.py      # 桌面小组件
python tools\record_ui_test.py        # 「记录」按钮 / 结果窗「存入」/ 快速入口 / 悬浮球菜单
python tools\toolbar_copy_test.py     # 复制按钮与剪贴板恢复的竞态保护
```

真机验收（需要 dsh 在跑）：`/select-tools` 看状态 → 划词弹工具栏 → 联系大肥鱼发一条 →
侧栏出现新会话 → 打开侧栏「日历 · 待办 · 收藏」看数据 → 退出 DSH 后 `pythonw` 进程消失。

## 八、回滚

合并前的 `dsh-personal-hub` 整包备份在会话临时目录的 `dsh-personal-hub-backup-*.zip`；
要回到旧形态：解开备份到工作区、用插件管理器重新 `install_bundle` 那个目录，并按备份里的
`package.json` / `cordis.patch.yml` 恢复配置；旧的 `dsh-select-tools`（0.2.x）里 Python 侧还
带 `plugin_status` 探测，能直接认回独立插件。

## 九、版本更新

插件只按 npm registry 分发，安装和升级都交给 DSH 自带的插件管理（npm）：在 DSH 的插件页手动更新，或由 agent 通过 `plugin_manager` 更新到新版本。版本查询、兼容性检查、失败回滚由 DSH 负责。

插件自身不检查版本、不自动更新：没有升级开关或按钮，没有 `autoUpdate` 相关配置，`/select-tools` 没有 `update` 子命令，也不维护 `select-tools-update.json`。

### 0.9.9 兼容

- 适配 DSH 0.4.0-rc.1：定时器服务注入键从 `timer` 改为 `std:timer`。
- 声明 `engines.dsh: ^0.4.0-rc.1`。
- 截图 / GIF 录制前不再隐藏翻译结果窗，结果窗可被截进图里（详见 `app/README.md`）。

### 0.9.8 修复与改进

- **修复翻译结果窗误收起**：修复阅读几秒后结果窗自动关闭的问题。前台判断改为同时记录 HWND 与 PID，同一程序的其他顶层窗口不再算切走；已排期的 1.6 秒延迟收起，在点击、滚动、按键操作工具栏或结果窗以及开始朗读时会撤销，真正收起结果窗时写日志。
- **支持截图选区二次调整**：确认选区后（含内联标注中）可拖四边或四角调整裁剪范围（最小 12×12 且夹在屏幕内），默认「选择」工具下拖选区空白处可整体平移选区框（宽高不变）。已有标注原位保留，撤销/重做历史一并平移，松手后自动复制按新裁剪刷新。
- **统一截图标注双击完成**：任意标注工具下双击画面都直接复制并关闭，序号工具双击会自动回滚第一下生成的临时序号（单击仍连续编号），不再残留零尺寸形状或孤立笔点。
- **贴图窗口缩放与标注入口**：悬停出现「标注 / 关闭」按钮，点「标注」以当前裁剪进入标注画布（保留右键「标注…」）。支持滚轮以光标为锚缩放 10%–500%、`+`/`-` 键居中缩放、`Ctrl+滚轮` 调不透明度 25%–100%；内容几何与阴影/外圈分离，缩放更顺滑。
- **调整默认快捷键并拒绝冲突**：剪贴板贴图默认热键由 `F2` 改为 `F4`（旧默认值自动迁移一次，自定义值及 `F4` 已被占用时保留原值），其余默认保持截图 `F1`、划词翻译 `Ctrl+Alt+T`、字幕 `F3`。重复绑定会被拒绝，字幕窗「停止」按钮显示实际配置的热键。
- **截图期间抑制气泡与 Toast**：抓屏前与浮层显示期间自动收起并抑制悬浮球气泡和 Toast，不再盖在冻结画面上或被截进底图。期间 DSH 状态照常累积，取消、完成或失败时均自动恢复并解除抑制。

### 0.9.7 修复

- 截图标注：双击复制在文字工具下同样生效（新建的空文字框会先取消）；已选中的文字仍可再点一次慢慢进入改字。
- 截图标注：新增「选择」工具并设为默认；画好的矩形 / 椭圆 / 箭头 / 马赛克 / 画笔 / 文字可点选拖动，拖角或端点缩放，改色 / 粗细同步到选中标注，Delete 删除。选择工具下点在空白处拖动会平移整个选区框，选区大小不变、夹在屏幕内。
- 通讯录：修复后端 `{ value, type }` 电话 / 邮箱被前端当字符串渲染导致联系页崩溃、保存写回 `[object Object]` 的问题。
- WebDAV：切换不同源服务器会清空旧密码，不再把原服务器凭据发往新地址。
- 日历：全天事件只改一端时继承原类型并保留时长；联系人日期写入拒绝换行注入；冲突对比行级高亮字段对齐；生日无匹配联系人不再打开空编辑框；日历事件配色读取 `calendar.color`。
- Python 侧：带 BOM 的待办保持字节序并正确置顶插入；收藏编辑只允许改收藏目录内的 `.md`；Windows 保留设备名安全化；PowerShell 助手脚本统一带 BOM 写出；64 位显示器枚举补齐 ctypes 签名。
- 面板：新增待办与桌面小组件一致置顶；回车提交忽略中文输入法选词；修复本地缓存冲突的 404 误判与无匹配处理；同步工具注册随插件卸载回收。

## 许可证

**代码与脚本**采用 [MIT](LICENSE) © 2026 SongZijiang。

**角色形象与动画素材**（`app/assets/` 下的「大肥鱼」/鲸鱼娘二创形象及其动图）不适用 MIT，
按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 使用，**禁止商用**。
上游来源与派生过程见 [`app/assets/orb-avatar.SOURCE.txt`](app/assets/orb-avatar.SOURCE.txt)；
分发或二次创作这些素材时请遵守该许可，不要套用仓库根的 MIT。
