# 02 模块：Blender 原生界面体系研究报告

- 环境：Blender 5.3.1（build hash `6dba84d904e6`，2026-12-08 构建），Linux headless 无显示器
- 证据等级：A 实际运行验证 / B 官方文档或源码确认 / C 第三方资料 / D 理论推断未验证
- 一句话结论：**最终界面（三维视口 + 橙色对话框 + 文字记录）主体可纯 Python 插件实现**【A+B】；
  唯一硬骨头是**自绘输入框的中文 IME 组字**——Python 层拿不到组字状态【B/C】，
  需借原生文本控件承接，或系统级辅助程序，或改源码。语音转文字必须靠外部进程【C】。

---

## 1. 官方文档及原始链接

以下链接均经实际查证（搜索结果原文 URL 或实际打开验证），未查证到的不写 URL。
注意：查证时 docs 站点 latest 手册显示为 5.1、API 有 main/current 入口；5.3 专属页面未单独查证到，不编造。

| 主题 | 链接 | 证据 |
|---|---|---|
| Areas / Maximize / Focus Mode（藏顶栏状态栏次级 region） | https://docs.blender.org/manual/en/latest/interface/window_system/areas.html （已打开验证，页面标题 Blender 5.1 Manual） | B |
| GPU 模块（gpu / from_builtin / draw handler 示例） | https://docs.blender.org/api/main/gpu.html （已打开验证） | B |
| bpy.app.timers | https://www.blender.org/api/current/bpy.app.timers.html | B |
| blf 字体绘制（3.5 版页面，函数签名以 5.3.1 实测 dir(blf) 为准） | https://docs.blender.org/api/3.5/blf.html | B |
| Operator / Modal 执行（旧版页面，机制未变；5.3.1 以实测注册为准） | https://docs.blender.org/api/blender_python_api_2_75_4/bpy.types.Operator.html | B |
| API 索引（show_region_* 等属性） | https://docs.blender.org/api/5.4/genindex-S.html | B |
| IME 源码提交（macOS 中文/韩文输入，GHOST 层） | https://projects.blender.org/archive/blender-archive/commit/0ef794b5534ab28901cbb18d69ba0e6642439ba9 | B |
| IMEBridge 扩展页（第三方，见第 4 节） | https://extensions.blender.org/add-ons/imebridge/ | C |

本机安装包内自带官方模板（证据 B，路径实测存在）：
`5.3/scripts/templates_py/Operator/modal.py`、`modal_draw.py`、`modal_view3d.py`、`modal_timer.py`、
`UI/panel.py`、`UI/menu.py`、`UI/pie_menu.py`、`Gizmo/simple_2d.py` 等。

## 2. Blender 源码对应文件路径

依据分两类：(i) 本机 5.3.1 安装包内实际存在的文件【A 实测 ls】；(ii) 官方仓库路径，
由查证到的提交 diff / 文件头注释确认【B】。C/C++ 源码不在安装包内，未逐文件核对 5.3 分支现状，标 B 的是「路径与职责经官方提交确认」。

Python 层（安装包内实测存在）【A】：

- `5.3/scripts/startup/bl_ui/space_view3d.py`、`space_view3d_toolbar.py`、`space_view3d_sidebar.py`：3D 视口 header/工具栏/侧栏的 Panel/Menu 定义
- `5.3/scripts/startup/bl_ui/space_topbar.py`、`space_statusbar.py`：顶栏/状态栏
- `5.3/scripts/startup/bl_ui/space_outliner.py`、`properties_*.py`、`space_dopesheet.py` 等：其余 editor 界面
- `5.3/scripts/modules/gpu_extras/`：`batch_for_shader` 等
- `5.3/scripts/templates_py/`：官方最小示例模板

C/C++ 层（官方仓库路径）【B】：

- `source/blender/editors/screen/area.c`、`screen_edit.c`：area 分割/合并/全屏（screen_full_area）
- `source/blender/editors/include/ED_screen.h`：screen 编辑器接口
- `source/blender/editors/space_view3d/space_view3d.c`：SpaceView3D region 管理（文件头 `\file blender/editors/space_view3d/space_view3d.c` 经查证）
- `source/blender/makesdna/DNA_screen_types.h`：ScrArea/ARegion/bScreen 数据结构
- `source/blender/python/intern/bpy_app_timers.c`：timers Python 绑定
- `source/blender/python/generic/blf_py_api.c`：blf Python 绑定
- `intern/ghost/intern/GHOST_WindowCocoa.*`、`GHOST_ImeWin32.h`：IME（macOS NSTextInputClient / Windows IMM32）

## 3. 核心类、函数及其调用关系

层级（手册原文：Window → Screen → Areas → Editors → Regions → Panels → Controls）【B】，
5.3.1 headless 枚举实测【A】：

```
WindowManager (bpy.context.window_manager)
 └─ windows[] : Window ── workspace / screen / global_areas[TOPBAR, STATUSBAR] / modal_operators
WorkSpace (bpy.data.workspaces, 11 个) ── screens[]
Screen (bpy.data.screens) ── areas[] / show_statusbar / show_fullscreen(只读)
Area ── type(20 种枚举) / spaces / regions / show_menus / x,y,width,height(只读)
Region ── type(17 种枚举: WINDOW/HEADER/UI/TOOLS/TOOL_HEADER/HUD/...) / alignment / tag_redraw()
SpaceView3D ── show_region_header/tool_header/toolbar/ui/hud/asset_shelf / show_gizmo* / region_3d
```

关键 API 与调用关系：

- **隐藏界面**：`SpaceView3D.show_region_* = False`【A】+ `Screen.show_statusbar = False`【A】+
  `bpy.ops.screen.screen_full_area(use_hide_panels=True)`（焦点模式，连顶栏/状态栏/其余 area 一起藏）【A+B】。
  顶栏与状态栏不在 `screen.areas` 里，而是 `window.global_areas`【A】，且**没有 show_topbar 属性**【A 枚举 Screen 属性确认】，
  所以藏顶栏只能靠焦点模式（或拖拽折叠，无 Python API）【B/D】。
- **自绘悬浮层**：`bpy.types.SpaceView3D.draw_handler_add(cb, args, 'WINDOW', 'POST_PIXEL')` 返回句柄，
  `draw_handler_remove(handle, 'WINDOW')` 注销【A 注册/注销实测】；回调内用
  `gpu.shader.from_builtin('UNIFORM_COLOR')` + `gpu_extras.batch.batch_for_shader` 画矩形【B】，
  `blf.size/position/color/draw` 画字【A 函数存在性 + dimensions 实测；实际绘制 B】，
  `gpu.state.blend_set('ALPHA')` 做半透明，用完恢复 `'NONE'`【B/C】。
  POST_PIXEL 是 region 像素坐标（原点左下）【B/C】；POST_VIEW 是三维世界坐标。
- **事件监听**：`Operator.invoke` 里 `context.window_manager.modal_handler_add(self)` 后 return `{'RUNNING_MODAL'}`，
  之后每个事件进 `modal(context, event)`；return `{'PASS_THROUGH'}` 把事件还给原生处理，
  `{'RUNNING_MODAL'}` 吞掉，`{'FINISHED'}/{'CANCELLED'}` 结束【B，类注册 A】。
  Event 属性实测含 `type/value/unicode/ascii/mouse_x/mouse_y/mouse_region_x/mouse_region_y/shift/ctrl/alt/oskey/is_repeat`【A】。
  事件分发顺序（GHOST → WindowManager → keymap/modal 链 → area/region handler）为 B 级常识，
  本模块未做 GUI 事件顺序实验，Pilot 常驻 modal 与原生工具 modal（如 G 移动）的先后关系需 GUI 验证【D】。
- **UILayout**：`Panel/Menu/Header.draw(context)` 里 `self.layout.row()/column()/operator()/prop()`【B】；
  原生控件自带主题、IME、剪贴板，但外观不可定制成橙色悬浮框【D】。
- **Gizmo**：`bpy.types.Gizmo/GizmoGroup` 子类【A 类型存在，B 用法】，适合画圈把手等，
  但本模块未做实验，归 03 模块细化。
- **低频刷新**：`bpy.app.timers.register(fn, first_interval=...)`【A 注册/注销实测，B 签名】；
  modal 内 `window_manager.event_timer_add(秒, window=...)` 产生 TIMER 事件【B】；
  `area.tag_redraw()` / `region.tag_redraw()` 请求重绘【A 存在性】。

## 4. 可复用开源项目、仓库地址及许可证

查证到的（许可证以查证页面标注为准，未打开仓库逐文件核对，标 C）：

| 项目 | 地址 | 许可证 | 与本模块关系 |
|---|---|---|---|
| IMEBridge（输入法桥接） | https://extensions.blender.org/add-ons/imebridge/ | 页面未标注（未查到，不猜） | 证明「原生文本编辑中文输入需桥接」是真实痛点；支持 Blender 5.0–5.2、Windows/macOS【C】 |
| BlenderKit（ui_bgl.py 自绘 overlay） | https://raw.githubusercontent.com/BlenderKit/BlenderKit/main/ui_bgl.py | GPL-2.0-or-later（文件头）【C】 | gpu+blf 自绘浮层、状态恢复的成熟写法可参考 |
| plasticity-to-blender（浮动视口 UI） | https://github.com/krisppy/plasticity-to-blender | MIT【C】 | gpu+blf 浮动卡片 + 原生 N 面板切换 |
| ai-assistant-voice-cs（语音助手） | https://github.com/Polygonbeater/ai-assistant-voice-cs | MIT【C】 | faster-whisper 本地 STT 接入 Blender 的现成路线 |
| maris3d（离线小模型+语音） | https://github.com/slm4apps/maris3d | Apache-2.0【C】 | whisper.cpp 外部进程语音输入、文字填入 prompt 框的模式 |
| Blender 本体模板/插件 | 本机 `5.3/scripts/templates_py/`、`addons_core/` | GPL（随 Blender）【B】 | modal/draw/gizmo 官方最小示例，首选参考 |

未找到：专为「隐藏全部原生界面只留视口+自绘对话框」的成熟开源插件（本次搜索范围内）【C，结论限于本次查证】。

## 5. 最小可运行 Python 示例

文件：`02_pilot_interface_minimal.py`（本目录 + `examples/02_pilot_interface_minimal.py` 副本）。
包含：快照/隐藏/恢复、焦点模式切换、Draw Handler 橙色悬浮框 + 淡出记录、常驻 Modal
（未聚焦 PASS_THROUGH、点击底部或 Enter 聚焦、Esc 退焦、Ctrl+V 粘贴、F8 开关）。

headless 实测输出（2026-12-31，Blender 5.3.1）【A】：

```
PILOT02_SELFTEST_BEGIN
registered: True True
snapshot: {'workspace': 'Layout', 'screen': 'Layout', 'show_statusbar': True, 'space': {...}}
after_hide toolbar/header/statusbar: False False False
[pilot02] headless 跳过 show_region_hud=True（实测崩溃，GUI 需验证）
after_restore toolbar/header/statusbar: True True True
toggle_on: {'FINISHED'} areas: ['VIEW_3D']
toggle_off: {'FINISHED'} areas: ['PROPERTIES', 'OUTLINER', 'DOPESHEET_EDITOR', 'VIEW_3D']
draw_handler_registered: True
draw_handler_removed: True (回调未实际绘制，headless 无 GPU 上下文)
PILOT02_SELFTEST_END
```

需 GUI 验证（headless 跑不了）：橙色框实际绘制与位置、淡出效果、点击聚焦命中、
PASS_THROUGH 下原生视角/选择/移动手感、IME 组字、剪贴板中文粘贴、F8 快捷键。

## 6. 已知限制、常见错误及解决方法

### 三类划分总表

| 能力 | 纯 Python | 系统级辅助 | 改源码 |
|---|---|---|---|
| 藏次级 region/状态栏/顶栏/其余 area、视口最大化、恢复 | ✅【A】 | | |
| 橙色悬浮框、淡出记录、自绘临时工具栏 | ✅【A/B/D】 | | |
| 鼠标键盘监听与原生共存（PASS_THROUGH） | ✅【B，GUI 待验】 | | |
| 英文文本输入、快捷键、按需开关原生工具栏 | ✅【A/B】 | | |
| 复制粘贴 | ✅ GUI【B】（headless 为空【A】） | | |
| **自绘框中文 IME 组字/候选窗** | ❌ 无 API【B/C】 | ⚠️ 辅助程序代打/代填 | ⚠️ 暴露 composition 事件 |
| 原生控件中文输入（弹窗/面板 StringProperty） | ✅ 借原生【B/C】 | | |
| 语音转文字 | ❌ 无内置 STT【C】 | ✅ whisper 外部进程/系统听写【C】 | |
| 完全去掉窗口边框/标题栏等 OS 级外观 | ❌ | ⚠️ | ⚠️ GHOST 层 |

### 重点问题

1. **中文输入法 IME**：Blender 原生 IME 只服务原生文本按钮，GHOST 层处理组字
   （Windows IMM32 `GHOST_ImeWin32`、macOS `NSTextInputClient`，2021 年补齐中/韩文）【B】。
   自绘框靠 modal 读 `event.unicode` 时，组字中的拼音字母会直接进来、候选窗位置也无从控制【D 推断，
   依据是 Python 层无 composition 相关 API，Event 属性枚举中无 IME 字段【A】】。
   第三方 IMEBridge 的存在说明原生文本编辑的中文体验本身就需桥接【C】。
   **解法排序**：① 输入承接用原生控件（`invoke_props_dialog` 弹窗或常驻小 Panel 的 StringProperty，
   外观让步、IME/粘贴/选词全原生）【B/C】；② 自绘框只做显示+英文，中文走系统听写/辅助程序把成稿文字送入【D】；
   ③ 改 GHOST/WM 源码把 composition 事件暴露给 Python【D，成本最高】。
   用户是 Windows 环境，最终必须在 Windows GUI 实测微软拼音/搜狗等表现，本模块未测【未解决】。
2. **复制粘贴**：`window_manager.clipboard` 是唯一入口【B】；headless 写入后读回为空【A】，
   说明它直通系统剪贴板、无窗口即无剪贴板。GUI 中文粘贴、粘贴多行需实测【未解决】。
   自绘框需自己处理 Ctrl+V/Ctrl+C、光标、选区——原生控件则全免费【D】。
3. **语音转文字**：Blender 无内置 STT【C】。现成路线都是外部进程：whisper.cpp / faster-whisper
   转文字后填入输入框（maris3d、ai-assistant-voice-cs 均如此）【C】；或用 Windows 系统听写
   直接打进原生文本框【D】。把 whisper 塞进插件进程会涨内存，与极轻量目标冲突，推荐辅助进程【D 判断】。
4. **自定义界面与原生鼠标共存**：靠 modal 的 PASS_THROUGH 分流——未聚焦全放行，
   聚焦后只吞键盘、鼠标在框外仍放行【B 机制，示例已按此写】。风险：常驻 modal 与原生工具
   modal（移动/旋转等）的事件先后、以及画圈模式与选择操作的冲突，需 GUI 实验【D/未解决】。
5. **按需显示/隐藏原生工具栏**：`show_region_toolbar/tool_header/ui` 开关即时生效【A headless】；
   焦点模式下次级 region 被整体藏掉，此时再开单个 region 是否可见未验证【未解决，GUI 测】。
   临时工具栏三条路：自绘按钮+命中测试（外观自由、要自己做交互）/ 动态注册 Panel 类（原生控件、
   注册注销时机需实验）/ popover 弹窗【D】。
6. **完整恢复原界面**：进入前快照（show_region_*、show_statusbar、workspace/screen 名），
   退出时 `screen_full_area` 切回 + 逐项恢复【A headless 跑通】。注意用户在 Pilot 模式中途
   手动改布局、切换 workspace、打开新文件时快照失效，需做失效检测【D】；
   插件被禁用/Blender 崩溃时 draw handler 与 modal 的清理（unregister 对称注销）【C 常见坑】。
7. **降低重绘频率**：draw 回调每次重绘都跑，里面禁止遍历 bpy.data、禁止重建 shader/batch，
   按尺寸缓存【C】；只在状态变化时 `tag_redraw()`，淡出动画用 0.5 秒 TIMER 低频触发、
   无记录时不 tag【示例已实现，D】。实际 CPU/内存占用未测，任务书的 <1%/<50MB 是目标不是实测【明确区分】。
8. **headless 特有坑（实测）**【A】：`gpu.init()` 在无 libEGL 环境直接 abort；
   `gpu.shader.from_builtin` 无 GPU 上下文报 SystemError（shader 必须在 draw 回调内惰性创建）；
   `show_region_hud=True` 让 background 进程崩溃；`show_region_*` 连设顺序敏感
   （asset_shelf 后关抛 read-only，先关 asset_shelf/hud 正常）；`window.workspace = ...`
   在 background 下赋值不生效；`bpy.data.workspaces/screens` 无 new/remove；
   `Region.width/height`、`Area.x/y/width/height` 只读，不能直接摆尺寸。
   这些是否在 GUI 下同样发生，未验证，不得外推【A 限于 headless】。
9. **常见错误**【C】：draw handler 不存句柄导致无法注销、禁用插件后残留绘制；
   `gpu.state` 不恢复污染后续绘制；用已移除的 `bgl` 模块（5.x 已删）；`blf.size` 带 dpi 参数的旧写法；
   builtin shader 名带 `2D_/3D_` 前缀的旧写法（4.0+ 已去掉，实测示例用 `UNIFORM_COLOR`）。

## 7. 机器可读 JSON

`interface_capabilities.json`（本目录）：21 项能力逐项标注实现方式、三类划分、证据等级，
外加 9 项 headless 实验记录。

## 8. 可行性实验及结果（headless 实测，Blender 5.3.1）

| 编号 | 实验 | 真实结果 | 证据 |
|---|---|---|---|
| E1 | 枚举 workspace/screen/area/region | 11 个 workspace；Layout areas=[PROPERTIES, OUTLINER, DOPESHEET_EDITOR, VIEW_3D]；VIEW_3D regions 含 HEADER/TOOL_HEADER/ASSET_SHELF/TOOLS/UI/WINDOW；`global_areas=[TOPBAR(h=27), STATUSBAR(h=23)]`；Area 枚举 20 种、Region 枚举 17 种 | A |
| E2 | draw handler 注册/注销 | 返回 PyCapsule，注销 OK，回调不执行 | A |
| E3 | gpu/blf | 导入 OK；`from_builtin` 报 SystemError 需 gpu.init；`gpu.init()` abort（缺 libEGL）；`blf.dimensions(0,'中文测试 Pilot')` size20 → (126.0, 20.0) | A |
| E4 | 焦点模式往返 | `screen_full_area(use_hide_panels=True)` → FINISHED，areas 4→1（仅 VIEW_3D）→ 再调 1→4 | A |
| E5 | modal 类注册 / timers / keymap | 注册后 `bpy.ops.pilot.probe_modal` 存在；timers 注册/注销/is_registered 正常；addon keymap 增删 F9 正常 | A |
| E6 | 剪贴板 | `wm.clipboard='hello'` 后读回 `''` | A |
| E7 | show_region_* 开关 | 逐个切换 OK；连设顺序敏感；hud=True 崩溃；asset_shelf True→False 抛 read-only（详见第 6 节） | A |
| E8 | workspace 切换 | `window.workspace=Modeling` 后读回仍 Layout；`bpy.ops.workspace.workspace_add.poll()` headless 报错 | A |
| E9 | 示例插件自测 | 快照/隐藏/恢复/焦点切换/handler 全程跑通，输出见第 5 节 | A |

未做性能测试：界面重绘 CPU、内存增量均未测，不填估算数字。

## 9. 尚未解决的问题

1. Windows GUI 下自绘框 + 微软拼音/搜狗 IME 的实际组字表现（拼音字母是否直入、候选窗位置）——决定输入承接方案。
2. 原生 StringProperty 弹窗在焦点模式下弹出时，顶栏/其余 area 是否会被带回来、弹窗位置与样式。
3. 常驻 modal 与原生工具 modal（G/R/S、框选等）的事件顺序与冲突；画圈手势与选择/视角的仲裁（与 03 模块衔接）。
4. 焦点模式中单独打开某个原生 region（如工具栏）是否可见、布局是否错乱。
5. 动态注册/注销 Panel 类做临时工具栏的稳定性、重绘时机、与 undo 的关系。
6. 恢复快照在用户中途改布局/切 workspace/开新文件时的失效处理；多窗口（area_dupli）时 Pilot 模式的作用域。
7. GUI 下 show_region_hud/asset_shelf 是否还有 headless 那种顺序/崩溃问题；高 DPI 缩放下 POST_PIXEL 坐标与 blf 字号。
8. 语音辅助进程与 Blender 的通信方式选型（归 05 模块）、系统听写打进原生框的实际效果。
9. 空闲 CPU/内存实测（需 GUI + 性能采样，本阶段未测）。

## 10. 推荐技术路线及备选方案

**推荐（纯 Python 插件）**【A/B 支撑，整体组合为 D 待 GUI 验证】：
焦点模式 `screen_full_area(use_hide_panels=True)` 藏全部原生界面 + 进入前快照保证恢复；
POST_PIXEL draw handler 自绘橙色框与淡出记录（shader/batch 缓存、低频 tag_redraw）；
常驻 modal 以 PASS_THROUGH 分流鼠标键盘；**文本输入承接优先用原生控件**
（弹窗或极小 Panel 的 StringProperty）保中文 IME 与粘贴，自绘框负责显示与状态；
语音走外部辅助进程转文字后送入。临时工具栏先用自绘按钮，复杂参数再弹原生 popover。

**备选一（纯自绘输入）**：自绘框 + modal 读 unicode，英文流畅、中文靠粘贴/听写/辅助程序送成稿。
外观最统一，但中文打字体验最差，除非 GUI 实测证明 IME 组字能被 modal 正确拿到。

**备选二（系统级辅助程序做输入层）**：独立小窗/托盘程序承接输入法与语音，文字经 socket 送 Blender
（与 05 模块 MCP 通道合并）。IME 体验最好，但多一个进程、焦点切换需处理。

**备选三（改 Blender 源码）**：在 GHOST/WM 层把 IME composition 事件暴露给 Python、
或给顶栏加 show 开关。最彻底，但要维护 fork，与「插件」定位冲突，仅在前两条被实测否决后考虑。

下一步最小 GUI 实验（按优先级）：① Windows 上跑示例，验橙色框绘制/聚焦/PASS_THROUGH 手感；
② 自绘框中文 IME 实测；③ 原生弹窗输入在焦点模式下的表现；④ 焦点模式内开原生工具栏。
