# 04 Blender 实时执行体系——研究报告

> 环境：Blender 5.3.1（Linux x64，headless `--background`，无显示器），内嵌 Python 3.13.13。
> 证据等级：A 实测 / B 官方文档源码 / C 第三方 / D 推断。
> **性能目标（任务书研发目标，非实测）**：本地指令 <50ms、缓存组合指令 <200ms、空闲额外内存 <50MB、空闲 CPU 增量 <1%。下文所有数字均为本机实测或明确标注的推断，不把目标写成结果。
> **测量环境警告（A）**：云主机为共享 CPU（约 1.5 核配额），且测量时其他模块的 Blender 基准在并行运行（load average 1.3–2.5）。绝对耗时偏慢且有尖峰；中位数与最小值一并给出，相对量级（快路径 vs 慢路径差两个数量级）可信，绝对值到用户真机需复测。

## 0. 核心结论（先说账）

1. **主线程提交的唯一正道是队列 + `bpy.app.timers`**（B 官方示例明示：不要在别的线程任意时刻改 Blender 数据，用 `queue.Queue` 收集、等 Blender 回到正确状态再执行）。外部线程只做网络/推理/纯计算，碰 `bpy` 的代码一律进队列、主线程 drain。
2. **headless 下 timers 注册成功但永不触发**（A 实测：注册后 `is_registered=True`，脚本内 sleep 0.3s 触发 0 次）。没有窗口事件循环就没有 timer/modal。GUI 下的行为本环境测不了，标未验证。
3. **局部网格修改的快慢差在写入口，不在算法**（A）：100 万顶点全量写坐标，`mesh.attributes["position"].data.foreach_set("vector", buf)` 约 **1.1ms**；`mesh.vertices.foreach_set("co", buf)` 约 **325ms**，差约 300 倍。逐顶点 Python 循环写 7 万个受影响点约 518ms。**结论：坐标读写只走 position 属性 foreach + numpy，禁用 vertices.foreach 与逐顶点循环做批量写。**
4. **连续操作场景用「增量快照 + 参数化重放」完全成立**（A）：只存受影响顶点的索引/原始坐标/权重（20 字节/顶点），当前状态恒等于 `base + weight × amplitude × direction`。"再高一点/减半/恢复"都是一次换参数重算，恢复后与原始坐标最大误差 **0.0**（逐位相等），不复制整网格、不复制场景、无浮点漂移累积。
5. **合并撤销靠手动 `undo_push` 划界，不靠 Operator 的 UNDO 选项**（A）：background 下经 `bpy.ops` 调用带 `{'REGISTER','UNDO'}` 的自定义 Operator，执行后 `ed.undo()` 并没有撤销它（z 仍为 1.0）。而"会话开始 push 一次 → 多次修改 → 提交时 push 一次 → undo 一次"实测一次回到最初状态。GUI 下经界面调用 Operator 的入栈行为本环境测不了（未验证），但 Pilot 的指令本来就从队列进、不经界面，手动 push 是确定可控的路线。
6. **depsgraph 不要主动刷**（A+B）：改完只 `mesh.update()` 标脏（约 0.001ms），视口下一帧自然求值；无修改器时 `view_layer.update()` 实测约 0.003ms（近乎空转），带 Displace 修改器时改参数+求值约 2.0ms（10 万顶点）。真正贵的是修改器/几何节点求值本身，不是标脏动作。预览期不读 evaluated mesh，就不付求值钱。
7. **空闲成本可以压到可忽略**（A+D）：空队列 drain 单次约 5µs；即使 100Hz 轮询也是 0.5ms/s ≈ 0.05% 单核（D 推断，未在 GUI 实测）。队列+增量快照的常驻内存是 KB–MB 级（见 §8），<50MB 目标在设计上宽裕，但 GUI 空闲总内存本环境测不了。

## 1. 官方文档及原始链接（B，均已查证可达）

| 主题 | 链接 |
|---|---|
| Application Timers `bpy.app.timers` | https://docs.blender.org/api/current/bpy.app.timers.html |
| Application Handlers `bpy.app.handlers` | https://docs.blender.org/api/current/bpy.app.handlers.html |
| Depsgraph 类型与 evaluated 示例 | https://docs.blender.org/api/current/bpy.types.Depsgraph.html （搜索索引中的 current 版；2.80 版同页可达：https://docs.blender.org/api/2.80/bpy.types.Depsgraph.html ） |
| `ID.update_tag(refresh={'OBJECT','DATA','TIME'})` | https://docs.blender.org/api/4.1/bpy.types.ID.html |
| `bpy.ops.ed.undo / undo_push / redo` | https://docs.blender.org/api/4.1/bpy.ops.ed.html |
| 官方 timers+线程队列示例（源码仓） | https://projects.blender.org/archive/blender-archive/src/commit/be9800e8da4ba929acde2c814889f7bc1669c7be/doc/python_api/examples/bpy.app.timers.5.py |
| Modal Operator 官方示例 | https://projects.blender.org/archive/blender-archive/src/commit/75a6d3abf75f3082adf5240ae34973844c0d9a09/doc/python_api/examples/bpy.types.Operator.5.py |
| 源码目录布局（官方开发者文档） | https://developer.blender.org/docs/features/code_layout/ |
| Undo 步数/内存上限/Global Undo（手册） | https://docs.blender.org/manual/en/2.91/editors/preferences/system.html （版本较旧，概念仍适用；当前版路径未逐一核对） |

官方 timers 示例原文要点（B）：「You should never modify Blender data at arbitrary points in time in separate threads. However you can use a queue to collect all the actions that should be executed when Blender is in the right state again.」并给出 `queue.Queue` + `timers.register(execute_queued_functions)` 返回 1.0 周期执行的范式——本模块示例即在此基础上加合并/打断/预算。

## 2. Blender 源码对应路径

目录级为 B（官方 code layout 文档确认：`source/blender/depsgraph/` 依赖图、`source/blender/python/intern/` bpy 主体、`source/blender/blenloader/` 含内存 undo 文件系统、`source/blender/editors/` 编辑器与工具）。文件级多为 C（第三方源码追踪报告，未在本机逐行核对，引用时需复核）：

| 机制 | 源码路径 | 等级 |
|---|---|---|
| timers 注册（`BLI_timer_register` 封装） | `source/blender/python/intern/bpy_app_timers.cc` | C |
| 底层定时器 | `source/blender/blenlib/BLI_timer.h` 及 intern 实现 | C |
| 事件分发/modal/Operator 完成汇聚 | `source/blender/windowmanager/intern/wm_event_system.cc` | C |
| depsgraph 求值 | `source/blender/depsgraph/intern/depsgraph_eval.cc`、`DEG_depsgraph.h` | C |
| 场景刷新触发 depsgraph + handlers | `source/blender/blenkernel/intern/scene.cc` | C |
| undo 系统核心（步进/截断 redo） | `source/blender/blenkernel/intern/undo_system.cc` | C |
| undo 编辑器层（`ED_undo_push` 等） | `source/blender/editors/undo/ed_undo.cc` | C |
| memfile undo（按 ID 分块、与上一步共享相同块） | `source/blender/blenloader/intern/undofile.cc`、`writefile.cc` | C |
| depsgraph RNA 暴露（is_updated_* 标志） | `source/blender/makesrna/intern/rna_depsgraph.cc` | C |
| ID 变更类别记录 `recalc_*_undo_push` | `source/blender/makesdna/DNA_ID.h` | C |

## 3. 核心类/函数与调用关系

### 3.1 主线程与 Python 线程限制 / GIL
- Blender 的 UI、事件循环、depsgraph 求值调度、Python 解释器都在主线程串行运行；`bpy` API 不是线程安全的（B 官方示例 + C 多方一致）。子线程改 `bpy.data` 的后果是崩溃或数据损坏，且不保证当场暴露。
- GIL 意味着纯 Python 计算开再多线程也不加速（numpy 等释放 GIL 的库除外，D 通用知识）；线程的价值只有等 I/O（网络、AI 推理请求、文件）。重计算要么 numpy 向量化留在主线程（快且简单），要么子进程。
- 因此架构铁律：**子线程/子进程只产出"指令数据"，主线程队列 drain 是唯一执行点。**

### 3.2 `bpy.app.timers`
- `register(fn, *, first_interval=0, persistent=False)`；fn 无参，返回 `None` 注销、返回 float 为下次间隔秒数（B 官方文档，本机查证）。
- `first_interval` 是 keyword-only，位置传参报错（C，未在本机单独复测——示例代码按 keyword 写）。
- `persistent=True` 使 timer 在加载新文件后不被清除（B）。Pilot 的队列 pump 必须 persistent，否则用户打开新文件后 AI 就"聋"了。
- headless 不触发（A，§8）。GUI 下由窗口事件循环驱动，回调在主线程、事件之间执行（B/C）；回调里做重活直接冻界面，所以 drain 必须带时间预算分片（示例默认 8ms/tick，A 验证分片行为）。

### 3.3 Modal Operator
- `invoke` 返回 `{'RUNNING_MODAL'}` + `wm.modal_handler_add(self)` 后，`modal(context, event)` 随每个事件被调用；`wm.event_timer_add(interval, window=...)` 可自带 TIMER 事件（B 官方示例）。
- 适合：需要持续接收鼠标/键盘的交互工具（画圈！03 模块）、长任务分步推进且要响应 ESC 取消。
- 不适合：当通用指令队列的 pump——它占用一个 modal 槽位、要处理 PASS_THROUGH 否则吞输入、headless 完全不可用（A：background 下 invoke 返回 `{'PASS_THROUGH'}` 并报 Invalid operator call，`context.area is None`）。
- 分工建议（D）：队列 pump 用 timers；画圈/拖拽预览这类"人手在动"的交互用 modal；两者共享同一增量编辑状态对象。

### 3.4 Handler（`bpy.app.handlers`）
- 本模块相关：`depsgraph_update_pre/post`、`undo_pre/post`、`redo_pre/post`、`load_post`、`save_pre/post`；默认加载新文件时被清除，`@persistent` 装饰器保留（B）。
- A 实测：无变更时 `view_layer.update()` 不触发 pre/post（计数 0/0）；标脏后 update 触发各 1 次。即 handler 不是每帧噪声源，可以用来感知"用户手动改了场景/按了撤销"，从而使增量快照失效或重捕获。
- 警告（B 官方文档）：渲染期间 `frame_change_pre/post` 在渲染线程调用、视口在另一线程，handler 里改数据可致崩溃；depsgraph handler 里改数据会引发二次求值（C）。Handler 只做标记/失效通知，不做重活、不改数据。

### 3.5 Dependency Graph 与 Evaluated Mesh
- 原始数据（original）→ depsgraph 按依赖关系求值 → evaluated 副本（含修改器、约束、驱动、动画）。`context.evaluated_depsgraph_get()` 保证图已完全求值（可能昂贵，B 官方示例注释）；`obj.evaluated_get(dg)` 取 evaluated 对象；`obj.to_mesh()`/`to_mesh_clear()` 必须成对，否则泄漏（B/C）。
- 标脏路径：改原始网格坐标后 `mesh.update()` 或 `obj.update_tag(refresh={'DATA'})` 只打标记（A：约 0.001–0.002ms），求值推迟到视口刷新或显式 `view_layer.update()`/`depsgraph.update()`。
- 减少更新的三条（A+D）：① 预览期只改原始数据+标脏，不读 evaluated；② 多条参数指令合并后再标脏一次（队列 coalesce 天然做到）；③ 不调用 `scene.update()` 式全量刷新（该 API 已移除，B/C），只对改动的 ID 标脏。
- 注意：evaluated mesh 是只读副本，往里写不回流原始数据（C）。圈选/修改的对象若带修改器，"改原始顶点"与"用户看到的形状"之间隔着修改器栈——这是未解决问题（§9），本模块实验均为无修改器网格 + 一个 Displace 修改器对照。

### 3.6 Undo/Redo
- 全局 undo 是 memfile 快照式：每步保存场景状态（按 ID 分块、未变块与上一步共享，C），步数与内存上限可在偏好设置（B 手册）。栈是线性的：undo 后做新修改，redo 段被截断（C）。
- `bpy.ops.ed.undo_push(message=...)` 手动加步，官方文档标注 "internal use only"（B）——能用，但语义要自己划界（A 实测轨迹见 §8）。
- background 模式 undo 默认禁用：未 push 前 `ed.undo()` 抛 `RuntimeError: Undo disabled at startup in background-mode (call ed.undo_push() to explicitly initialize)`（A）。栈底再 undo 抛 poll failed（A）。调用方必须 try 包裹，不能假设成功。
- 经 `bpy.ops` 从 Python 调 Operator 不自动入栈（A，至少 background 下如此；C 亦有相同报告）。这意味着 Pilot 若只靠 Operator 的 UNDO 选项，用户按 Ctrl+Z 可能撤不掉 AI 的修改，或撤到更早的用户操作——必须手动 push 划界。
- undo 后旧的 Python 对象引用可能失效（指向已释放数据，访问抛 ReferenceError，C；本模块示例用"按名字重新解析 + 拓扑计数校验"防御，A 验证了正常路径，失效路径未实测触发）。

### 3.7 内存与 GC
- Python 对象由引用计数 + 循环 GC 管理；Blender 数据块（ID）由 users 计数管理，users=0 的孤儿数据块不会自动消失，要 `bpy.data.orphans_purge()`（A：造 200 个孤儿 mesh 后 purge 一次清掉 200 个，约 1.25ms）或设 fake user。临时 mesh（`to_mesh()`）不 clear 就是泄漏（B/C）。
- A 实测 `gc.collect()` 一次约 27–84ms（本机噪声大）——不要在指令热路径里手动 collect；让它自然触发，缓存靠显式字节预算淘汰（§3.9）。
- 增量快照与全量缓冲都要预分配复用（示例的 `_full_buf`），避免每步分配 MB 级 numpy 数组给 GC 添活（D，量级由 §8 数字支撑）。

### 3.8 非阻塞队列（本模块示例实现，A 验证）
- `submit(fn, coalesce_key=None, interrupt=False)`：任意线程可调，只碰 `queue.Queue` 与锁。
- **合并（coalesce）**：同 key 参数指令只留最新。A：工作线程连发 10000 条，drain 只执行 1 条（最后一条），提交耗时约 18ms（即约 1.8µs/条），drain 约 0.05ms。
- **打断（interrupt）**：generation 代号递增，旧代任务 drain 时直接丢弃。A：50 条旧任务 + 1 条 interrupt 新指令，只执行新指令，50 条计入 stale_dropped。长任务要可打断必须自己分片并在片间查代号——队列只能丢弃"还没开始"的，停不下"正在主线程跑"的单条（D，架构事实）。
- **预算分片**：drain 带 ms 预算。A：100 个各 sleep 1ms 的任务，8ms 预算一 tick 执行 8 个、tick 总耗时 8.79ms，剩余留待下 tick。
- **异常隔离**：单条抛错不拖垮队列，后续任务照常执行（A：顺序 [1, 抛错, 3] 执行结果 [1,3]，errors=1）。回滚由任务自己负责（见 §3.10）。

### 3.9 缓存与重复计算
- 代码缓存：A 实测同一段约 200 行源码每次 `compile()` 约 6.3ms（中位数），预编译 code object 后 `exec` 约 0.044ms。AI 生成代码若要反复执行（参数预览重放），必须编译一次缓存 code object/函数，只换参数——这也是"缓存组合指令 <200ms"目标的落点之一。模块级 `import` 本身有 sys.modules 缓存，不要用 exec 重复加载同一模块（D）。
- 数据缓存：区域快照、权重、BVH 等按 (对象名, 拓扑版本, 区域 id) 做 key，带字节预算 LRU 淘汰；拓扑变化（顶点数变、undo、load）即失效（D 设计，失效信号来自 §3.4 handlers + 计数校验）。
- 避免重复计算：参数化重放本身就是去重——"减半"不重跑历史指令序列，只用新 amplitude 算一次（A）。

### 3.10 失败回滚与状态恢复
- 增量编辑的回滚 = `apply(任务前 amplitude)` 或 `restore()`，因为 base 永远在手（A：模拟中途抛错后恢复到任务前幅度 0.100，精确）。
- 通用指令（非参数化）的回滚靠 undo_push 划界：执行前 push，失败则 undo 回该点——但 undo 是全场景快照恢复，会连带撤掉期间用户自己的操作，只适合"整段会话"粒度（D）。细粒度优先增量快照，粗粒度兜底 undo。
- 指令执行前校验目标仍存在、拓扑未变（示例 `_resolve_mesh`），校验失败明确报错而不是写错地方（A 正常路径；失效分支为 D 设计未实测触发）。

## 4. 可复用开源项目与许可证（C，复用前须自行核对当前版本许可证）

| 项目 | 用途 | 许可证（第三方报告） | 备注 |
|---|---|---|---|
| ahujasid/blender-mcp（后改名 mcp-for-blender） | socket 线程 + `bpy.app.timers` 把指令搬上主线程的现成范式 | 早期 MIT；有报告称 2.4.0 起改 GPL-3.0-or-later | 架构可借鉴（队列+timer），任意代码执行面大，Pilot 不应照抄其权限模型 |
| Blender Lab `lab/blender_mcp` | 官方实验室 MCP 实现，同样 socket+主线程执行 | GPL-3.0-or-later（报告） | 与社区版协议不互通 |
| Blender 本体 | timers/depsgraph/undo 机制本身 | GPL | 插件分发涉及 GPL 传染问题，属产品决策不在本模块范围 |
| Python 标准库 `queue`/`threading` | 队列与锁 | PSF License | 示例直接使用 |

本模块示例为原创最小实现，未复制上述项目代码。

## 5. 最小可运行示例

文件：`example_04_queue_incremental.py`（已复制到 `examples/04_example_queue_incremental.py`）。
运行：`blender --background --factory-startup --python example_04_queue_incremental.py`
包含：`CommandQueue`（submit/drain/coalesce/interrupt/预算/异常隔离/timer 注册）+ `IncrementalRegionEdit`（增量快照/参数化重放/减半/恢复/按名重解析）+ 演示（工作线程连发 100 条合并为 1 条、连续操作四步、失败回滚）。
A 实测输出（1 万顶点）：受影响 692 点，快照 13840B（全量坐标 120000B 的 11.5%）；四步 apply 各约 0.06–0.07ms；回滚精确。

## 6. 已知限制与常见错误

1. 子线程直接改 `bpy.data` → 崩溃/损坏（B）。只许 submit。
2. headless 注册 timer/modal 以为会跑 → 永不触发/Invalid operator call（A）。headless 必须同步 drain；这也意味着 GUI 行为（timer 实际间隔、视口刷新合并）本阶段未验证。
3. 用 `vertices.foreach_get/set` 或逐顶点循环写坐标 → 慢 100–300 倍（A）。只走 position 属性 foreach。
4. 以为 Operator 的 `{'UNDO'}` 选项保证入栈 → Python 调用不入栈（A）。手动 `undo_push` 划界；且 undo_push 官方标注 internal use only（B），版本升级需回归测试。
5. undo 栈底/未初始化时调用 `ed.undo()` → 抛 RuntimeError（A）。必须 try。
6. undo/load 后继续用旧对象引用 → ReferenceError 或写错对象（C）。按名字/ID 重解析 + 拓扑校验。
7. handler 里改数据 → 二次求值甚至渲染期崩溃（B/C）。handler 只打标记。
8. `to_mesh()` 不 `to_mesh_clear()`、临时数据块不 purge → 内存只涨不落（B/C，A 验证 purge 有效）。
9. 每步预览都读 evaluated mesh / 主动 `view_layer.update()` → 修改器栈求值钱每步都付（A：Displace 一层约 2ms/10万顶点，复杂栈只会更贵，D）。预览只标脏。
10. timer 回调里做长活 → 界面冻结（B/C）。drain 预算分片；单条指令本身也要可分片或足够短，打断机制停不下正在跑的单条（D）。
11. `timers.register(fn, 0.1)` 位置传参 → TypeError，`first_interval` 必须 keyword（C）。
12. 参数指令不合并 → 连说"再高一点"或拖动时队列积压、执行过期参数（A 合并机制验证）。同 key 只留最新。
13. 在热路径手动 `gc.collect()` → 一次几十 ms（A）。靠预算淘汰，不靠手动 GC。
14. 把"减半"理解错：本模块按"最近一次增量减半"实现（0.1+0.1 → 0.15）；若用户指的是"总幅度减半"（→0.10），参数历史两种都能算，但语义需在产品层确认（§9）。

## 7. 机器可读 JSON

`execution_system.json`：机制清单、证据等级、实验数字、推荐参数（timer 间隔、drain 预算、快照字节公式）、未解决问题。与本报告同目录。

## 8. 实验与性能结果（A，headless 实测）

脚本：`benchmark_04.py`（综合）、`benchmark_04b_breakdown.py`（成本拆解+干净 undo）、`benchmark_04c_attribute_path.py`（属性快路径全规模）；结果 JSON 同目录，并已复制到 `benchmarks/`（04_ 前缀）。

### 8.1 连续操作场景（区域半径 0.3、平滑衰减权重，受影响约 7% 顶点）

四步：抬高 +0.1 → 再高 +0.1（总 0.20）→ 刚才增量减半（总 0.15）→ 恢复最初（0）。每步为一次参数化重放 apply（属性快路径）：

| 总顶点 | 受影响 | 快照字节 | 全量坐标字节 | 快照占比 | 单步 apply 中位数 | 恢复最大误差 |
|---|---|---|---|---|---|---|
| 10,000 | 692 | 13,840 B | 120,000 B | 11.5% | 0.058 ms | 0.0 |
| 99,856 | 7,004 | 140,080 B | 1,198,272 B | 11.7% | 0.410 ms | 0.0 |
| 499,849 | 35,197 | 703,940 B | 5,998,188 B | 11.7% | 2.136 ms | 0.0 |
| 1,000,000 | 70,536 | 1,410,720 B | 12,000,000 B | 11.8% | 4.746 ms | 0.0 |

- 快照公式：20 B/受影响顶点（索引 4 + 原始坐标 12 + 权重 4）。区域越小占比越低：固定小区域（半径 0.02）在 100 万顶点网格上只受影响 316 点、快照 6,320 B。
- 对照慢路径（同一场景 `vertices.foreach` 版 apply 中位数）：1 万→1.97ms、10 万→76.6ms、50 万→202ms、100 万→419ms。快路径快约 30–90 倍（且慢路径数字含并行噪声，拆解实验更干净，见 8.2）。
- 捕获快照成本（慢路径版测得，含全量读）：10 万顶点约 6.7ms、100 万约 115ms；改属性快路径后未单独复测捕获，推断显著更低（D，待复测）。
- 进程峰值 RSS 在跑完 100 万顶点网格全套实验后约 1.3GB——那是网格+depsgraph 本体，不是插件增量；插件增量（队列+快照+缓冲）为 KB–MB 级。空闲额外内存 <50MB 目标：设计上成立，GUI 实测未做。

### 8.2 写入口拆解（中位数）

| 操作 | 99,856 顶点 | 1,000,000 顶点 |
|---|---|---|
| `vertices.foreach_get("co")` 全量读 | 5.27 ms | 105.4 ms |
| `vertices.foreach_set("co")` 全量写 | 15.2 ms | 325.0 ms |
| `attributes["position"].data.foreach_set("vector")` 全量写 | 0.056 ms | 1.094 ms |
| numpy 只改受影响点（7%） | 0.256 ms | 4.68 ms |
| 逐顶点 Python 循环写受影响点 | 20.3 ms（7,004 点） | 518 ms（70,536 点） |
| `mesh.update()` / `update_tag` 标脏 | 约 0.001–0.002 ms | 约 0.001–0.002 ms |
| 标脏后 `view_layer.update()`（无修改器） | 约 0.003 ms | 约 0.003 ms |

且验证：不调 `mesh.update()`、只属性写 + `obj.update_tag(refresh={'DATA'})` + `view_layer.update()`，evaluated mesh 的 z 最大值正确更新（0.1455）——标脏足够，depsgraph 能看到新几何（A）。

### 8.3 depsgraph / 修改器对照（99,856 顶点）
- 无修改器：apply 后 `view_layer.update()` 约 0.003ms（近乎空转）；`evaluated_get` 约 0.004ms。
- Displace 修改器预览（顶点组权重+strength 参数）：改 strength+求值约 2.02ms 中位数/步；但建顶点组逐个 add 权重花了约 193ms（无批量 API，A）——区域权重若走顶点组，捕获成本反而大头。直接改原始网格+增量快照在捕获与单步上都更便宜；修改器路线的价值是非破坏性（原网格不动、strength 即参数、天然单步 undo），适合"预览未确认"阶段，确认后烘焙（D 建议）。

### 8.4 timers / modal / handlers（headless）
- timers：注册成功、`is_registered=True`、sleep 0.3s 触发 0 次（A）。
- modal：`context.area is None`，invoke 返回 `{'PASS_THROUGH'}` 并报 Invalid operator call（A）。
- handlers：干净状态 update 触发 0/0；标脏后 update 触发 pre/post 各 1（A）。

### 8.5 队列
- 合并：10000 条同 key 提交（工作线程，约 18ms）→ drain 执行 1 条（最新值），coalesced=9999（A）。
- 打断：50 条旧 + 1 条 interrupt → 只执行新指令，stale_dropped=50（A）。
- 异常隔离：[成功, 抛错, 成功] → 执行 [1,3]，errors=1，队列存活（A）。
- 预算分片：8ms 预算、每任务 1ms → 一 tick 8 个，tick 8.79ms（A）。
- 空 drain：约 5µs/次（A）。100Hz 轮询 ≈0.05% 单核（D 推断）。

### 8.6 undo 轨迹（99,856 顶点，干净序列）
- 未 push 先 undo：抛 "Undo disabled at startup in background-mode…"（A）。
- push(base) 约 1.55ms → 三次增量修改 z_max=0.1455 → push(raised) 约 1.94ms → undo 一次 z_max=0.0 → redo z_max=0.1455 → undo z_max=0.0 → 再 undo 抛 poll failed（栈底）（A）。
- 合并会话（1 万顶点）：push 一次 → 三次修改（z_max=0.1361）→ push 提交 → undo 一次 z_max=0.0（A）。多次修改合并为一次撤销成立。
- 带 UNDO 选项的自定义 Operator 经 bpy.ops 调用后 undo 不撤销它（A）。
- push 成本约 1.5–2ms（10 万顶点、memfile 分块共享，C 解释）；早期综合实验中 push 曾测到 68ms，系并行噪声/首次分配，不采信为典型值，但说明 push 不是零成本、不要每步参数预览都 push（D）。

### 8.7 代码缓存 / GC / 孤儿清理
- compile 每次约 6.3ms vs 预编译 exec 约 0.044ms（约 200 行源码，A）。
- `gc.collect()` 约 27–84ms（A，噪声大）；`orphans_purge()` 清 200 个孤儿 mesh 约 1.25ms（A）。

### 8.8 与性能目标对照（目标是任务书的，实测是本机的）
| 目标 | 实测（headless、共享 CPU） | 判断 |
|---|---|---|
| 本地指令 <50ms | 局部修改单步 0.06–4.7ms（1 万–100 万顶点）；队列提交约 1.8µs/条；空 drain 5µs | 执行段远低于目标；但端到端还含 AI/网络/界面刷新，未测 |
| 缓存组合指令 <200ms | 预编译 exec 0.044ms + apply 同上 | 执行段成立；组合指令的求值/修改器成本未测 |
| 空闲额外内存 <50MB | 队列+快照 KB–MB 级（快照 20B/受影响顶点） | 设计成立；GUI 空闲实测未做 |
| 空闲 CPU 增量 <1% | 空 drain 5µs，100Hz 轮询推断约 0.05% 单核（D） | 推断成立；GUI 实测未做。timer 间隔可在空闲时拉长/有指令时缩短（D） |

## 9. 尚未解决的问题

1. **GUI 实测全缺**：timer 实际触发间隔与抖动、视口刷新合并、modal 画圈与队列 pump 共存、空闲内存/CPU、经界面调用 Operator 的 undo 入栈——都需要有显示器的环境验证，本阶段全部未验证。
2. **带修改器/几何节点的目标对象**：圈选在 evaluated 形状上、修改落在原始顶点上，两者映射（细分后顶点数变化、镜像、阵列）未研究；增量快照的索引在拓扑变化后失效，失效检测目前只有顶点数+名字，改拓扑但顶点数不变的情况测不出来。
3. **"减半"等自然语言语义**：最近增量减半 vs 总幅度减半 vs 相对最初减半，参数历史都支持，但产品层要定口径并在文字记录里明示当前总幅度。
4. **多区域/多对象连续会话**：多个增量编辑叠加（先抬 A 区再抬 B 区、区域重叠）时 base 的合成与回滚顺序未实验；undo_push 划界与增量快照双轨并存时，用户中途按 Ctrl+Z 后快照如何失效/重捕获未实验（handlers 可感知，策略未定）。
5. **长指令打断**：单条指令在主线程跑超过预算时停不下来；哪些指令必须强制分片、片间检查点放哪，未定。AI 生成代码若死循环，主线程无抢占手段（只能靠执行前静态检查/超时子进程预演，D）。
6. **捕获成本复测**：属性快路径下快照捕获（含区域权重计算，与 03 模块衔接）未单独计时。
7. **undo_push 的 internal use only 风险**（B）：未来版本语义变化需回归；且 push 在大场景（多对象、贴图）下的真实成本未测。
8. **缓存淘汰策略**：快照/权重/code object 的字节预算与 LRU 参数未定；与 <50MB 空闲目标的联动未实测。

## 10. 推荐技术路线及备选

**推荐（主路线）**：
```
外部 AI/语音/网络（子线程或子进程，只产指令数据）
  → CommandQueue.submit（coalesce 合并参数类、interrupt 打断旧代）
  → bpy.app.timers(persistent, 间隔自适应 10–50ms) 主线程 drain（预算 8ms/tick）
  → 执行层：参数化增量编辑（增量快照 20B/点 + position 属性 foreach + numpy）
            或预编译缓存的组合指令（compile 一次、换参重放）
  → 只标脏不刷 depsgraph；会话开始/提交时 undo_push 划界（合并一次撤销）
  → handlers 只做失效通知（undo/load/depsgraph 变更 → 快照失效标记）
  → 失败：增量回滚 apply(旧参数)；粗粒度兜底 undo 到划界点
```
理由：每一段都有 A 级实测支撑（队列合并/打断/分片、属性快路径、参数重放精确恢复、undo 划界轨迹）；空闲成本可忽略；不依赖 modal 槽位；headless 可测（同步 drain）。

**备选 1：修改器/形状键非破坏预览**。区域权重进顶点组 + Displace strength（或形状键 value）做参数，确认后烘焙到原始网格。优点：原网格不动、天然单步 undo、与 Blender 原生工作流一致；缺点：建顶点组捕获贵（A：193ms/7 千点逐个 add）、每步付 depsgraph 求值（A：约 2ms/10 万顶点/一层修改器）、权重精度与区域表达受限。适合"预览未确认且用户可能手动接管"的场景。

**备选 2：Modal Operator 驱动执行**。用 modal+event_timer 做 pump 与交互合一。优点：与鼠标事件同通道、ESC 取消天然；缺点：占 modal 槽位、吞输入风险、headless 不可用、与画圈工具互相抢事件。只建议用于画圈/拖拽交互本身，不作通用队列。

**备选 3：子进程执行 + 结果回灌**。重计算/AI 代码预演放子进程（可超时杀掉），主线程只应用结果。优点：死循环可杀、不冻界面；缺点：数据搬运与状态同步复杂、延迟高。适合不可信生成代码的预演与大批量计算，不适合 50ms 级本地指令。

不推荐：子线程直接碰 bpy（B 明令禁止）；每步参数预览都 undo_push（成本+污染用户撤销栈）；用 vertices.foreach/逐顶点循环写坐标（A 慢两个数量级）。
