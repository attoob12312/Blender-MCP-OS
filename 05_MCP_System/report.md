# 05 MCP 与 AI 通信体系 — 技术报告

> Blender Pilot 第一阶段资料采集 · 查询/实验日期 2026-12-31 · 只研究与最小实验，未开发完整产品。
> 证据等级：A 实际运行验证 / B 官方文档或源码确认 / C 第三方项目或资料 / D 理论推断未验证。查不到的数据标 `unknown`。
> 配套文件：`projects.json`（项目比较机器可读）、`experiment_results.json`（实测原始数据）、5 个 `05_*.py` 示例（已复制到 `../examples/`）。

## 0. 结论先行

1. **三层必须分开**（B）：① MCP 协议层 = JSON-RPC 2.0 的方法与语义（tools/resources/prompts）；② 底层传输层 = stdio / Streamable HTTP（官方标准两种），TCP/WebSocket/Unix socket 是自定义传输；③ Blender 内部执行机制 = 网络线程入队 + `bpy.app.timers` 主线程执行。三层可独立替换，混谈是多数项目文档的毛病。
2. **现有五家 Blender MCP 全部同构**（C）：外部 MCP Server 进程（stdio 对 AI）+ Blender 内插件开本地 TCP socket（多为 9876）+ 队列/timers 回主线程。差异只在工具面（任意代码 vs 类型化）、认证（无 vs HMAC 签名）、事务（无 vs undo/diff/rollback）。**没有一家把 MCP Server 做进 Blender 进程内**——这不是偶然：MCP 官方 Python SDK 实测导入约 2.5 秒、进程峰值 RSS 约 53.6 MB（A，本机共享 CPU 环境），塞进 Blender 会直接吃掉「插件空闲 <50 MB」预算且拖慢启动。
3. **传输本身不是瓶颈**（A）：本机 loopback 小消息往返中位数 stdio 0.026 ms、Unix socket 0.043 ms、TCP 0.058–0.065 ms；MCP SDK 层 tools/call 中位数约 2.0–2.7 ms（约为裸传输的 30–100 倍，来自 SDK 的 pydantic 校验/会话 machinery）；而一次 LLM 推理是秒级。**真正决定体感的是：往返次数（batch 合并）、回包体积（增量 vs 全场景）、timers 轮询间隔、LLM 本身**，不是选 TCP 还是 Unix socket。
4. **全场景回包是可量化的浪费**（A，Blender 5.3.1 headless）：1000 个对象完整记录 342,313 字节/序列化 25.9 ms；摘要 49,313 字节；单对象增量 **74 字节**。完整 vs 增量差约 4600 倍。按需字段 + query 下钻 + 版本号增量必须是一等设计，不是优化项。
5. **安全默认全线不合格、只有一家及格**（C）：社区版与官方 Lab 版的 socket 均无认证、默认可执行任意 Python——本机任何程序连上 9876 就等于拿到用户权限的代码执行。blenderwright 的 HMAC 签名+序号+原始 Python 默认关是唯一可借鉴的默认。Blender Pilot 若默认开 `execute_python` 且 socket 无认证，等于把这条路原样复制。
6. **推荐架构 A**（见 §9）：Blender 内极薄插件（签名 TCP/Unix socket + 队列 + timers + 类型化指令白名单 + 增量回包）+ 外部独立 MCP Server 进程（stdio 对云端/本地 AI Host，Streamable HTTP 仅作可选远程）+ 本地常用指令直达通道绕过 LLM。备选架构 B（插件内嵌 MCP over Streamable HTTP）只在「必须单进程分发」时考虑。

## 1. 官方文档原始链接（统一标准 1）

| 主题 | 链接 | 证据 |
|---|---|---|
| MCP 架构总览（Host/Client/Server、数据层/传输层） | https://modelcontextprotocol.io/docs/2025-11-25/learn/architecture | B |
| MCP 传输规范（stdio / Streamable HTTP，2025-06-18 版） | https://modelcontextprotocol.io/specification/2025-06-18/basic/transports | B |
| MCP 传输规范（draft，含自定义传输应复用 stdio 分帧的建议） | https://modelcontextprotocol.io/specification/draft/basic/transports#custom-transports | B |
| MCP Python SDK 仓库（v1.26.0 README；本机实测装到 1.30.0） | https://github.com/modelcontextprotocol/python-sdk/blob/v1.26.0/README.md | B |
| Python SDK 客户端文档（ClientSession/stdio_client/streamable_http_client） | https://py.sdk.modelcontextprotocol.io/v1/client/ | B |
| Blender Lab MCP Server 官方页 | https://www.blender.org/lab/mcp-server/ | B |
| Blender Lab MCP 源码仓库 | https://projects.blender.org/lab/blender_mcp | B |
| Blender 许可证页（bpy 脚本发布须 GPL 兼容） | https://www.blender.org/about/license/ | B |
| Blender FAQ（插件/脚本 GPL 口径） | https://www.blender.org/support/faq/ | B |

版本提醒（C）：MCP 规范 2026-07-28 修订改为无状态（去掉 `initialize` 握手与协议级 session，每请求自带版本/能力，新增 `server/discover`）；2025-11-25 及以前为 legacy 握手式。本机 SDK 1.30.0 实测协商出协议版本 `2025-11-25`（A）。Python SDK v2 为 alpha、FastMCP 更名为 MCPServer（C）；现有 Blender 项目普遍钉 `mcp>=1.26,<2`（C）。**Blender Pilot 应钉 v1.x 并把协议版本协商做成可升级点，不要把 legacy 握手写死进架构。**

## 2. Blender 源码对应路径（统一标准 2）

本机只有 Blender 5.3.1 二进制发行包（`~/workspace/tools/blender-intent/blender-5.3.1-linux-x64/`），无 C/C++ 源码树；以下为上游源码路径（B/C，未在本机源码核对，标明来源）：

| 路径 | 与本模块关系 | 证据 |
|---|---|---|
| `source/blender/python/intern/bpy_app_timers.c` | `bpy.app.timers.register/unregister/is_registered` 实现，内部调 `BLI_timer_register(..., py_timer_execute, ...)`；回调返回 float=下次间隔、None=注销 | B（projects.blender.org 源码页） |
| `doc/python_api/examples/bpy.app.timers.5.py` | 官方示例：跨线程用 `queue.Queue` 收集动作、timer 在主线程排空；明示「不要在独立线程任意时刻修改 Blender 数据」 | B |
| `scripts/addons_core/`、`scripts/modules/`（发行包内实测存在） | 插件/扩展的运行时落点；通信插件以扩展形式装入此处 | A（本机目录清单） |
| `source/blender/windowmanager/`（事件循环） | timers 由窗口管理器事件循环驱动；`--background` 无事件循环时 timers 不触发（本机实测 §8.3，A） | A+C |
| Blender Lab `lab/blender_mcp` 仓库 `addon/blender_mcp_addon/`、`mcp/` | 官方实现：插件端 socket + 外部 server 包（`pip install git+https://projects.blender.org/lab/blender_mcp.git#subdirectory=mcp`） | B/C |

Blender 本体**没有**内置 LLM/MCP 连接功能，官方页明示三件外部工具须手动下载安装运行（B）。即通信层全部是插件+外部进程的事，不需要改 Blender 源码——这对 Blender Pilot 是好消息：纯插件路线成立。

## 3. 核心类、函数与调用关系（统一标准 3）

### 3.1 MCP 协议层（B）

- **Host**（AI 应用，如 Claude Code/桌面端、本地模型前端）：拥有模型、用户同意与安全策略，为每个 Server 创建一个 **Client**；**Client** 与单个 **Server** 一对一连接；**Server** 暴露三类原语。
- **Tools**（模型驱动）：`tools/list` 发现、`tools/call` 执行；每工具带 name、description、JSON Schema `inputSchema`，可带输出 schema 与注解（readOnlyHint 等）。
- **Resources**（应用驱动）：`resources/list`、`resources/read`，URI 寻址的只读上下文（如官方 Lab 版把完整 API/手册做成 Resources）。
- **Prompts**（用户驱动）：`prompts/list`、`prompts/get`，可复用模板（如 blenderwright 的 13 个专家 prompts）。
- 客户端侧原语：sampling / elicitation / roots / logging（2026-07-28 修订中 roots、sampling、logging 被弃用，C）。
- 线格式：JSON-RPC 2.0，UTF-8；request/response/notification 三类消息。工具执行错误应以工具结果 `isError` 回传而非协议错误（规范惯例，B）。

### 3.2 Python SDK（v1.x）调用链（B + A 实测）

```
服务端: FastMCP(name, log_level=...) 
        @mcp.tool() / @mcp.resource(uri) / @mcp.prompt()   # 类型标注+docstring 生成 schema
        mcp.run(transport="stdio" | "streamable-http" | "sse")
客户端: StdioServerParameters(command, args) 
        -> stdio_client(params) -> (read, write)            # 拉起子进程, 管道分帧
        -> ClientSession(read, write) 
        -> session.initialize()                             # legacy 握手/能力协商
        -> session.list_tools() / call_tool(name, args)
           session.list_resources() / read_resource(uri)
           session.list_prompts() / get_prompt(name, args)
远程:   streamable_http_client(url, http_client=httpx.AsyncClient)  # 同一 ClientSession
低层:   mcp.server.Server + mcp.server.stdio.stdio_server()          # 不用 FastMCP 时
```

实测要点（A）：`from mcp.server.fastmcp import FastMCP` 累计导入约 2.50 s（本机共享 CPU，user 时间约 0.97 s）；最小 server 峰值 RSS 53,588 KB；默认 `log_level="INFO"` 每请求往 stderr 打一行日志，示例已改 `WARNING`；stdio 下 stdout 是协议通道，任何 `print` 都会污染协议，日志只能走 stderr。

### 3.3 Blender 内部执行机制（B + A）

```
网络线程 (socket accept/recv, 验签, JSON解析)   --绝不碰 bpy--
   |  queue.Queue.put((cmd, done_event, holder))
主线程 bpy.app.timers 回调 (事件循环驱动)
   |  有预算地排空队列 -> 类型化指令分发 -> bpy.data / bpy.ops
   |  结果写 holder, done_event.set()
网络线程 sendall(长度前缀 + JSON 回包: 只含变化量+版本号)
```

依据：官方 timers 示例的 queue 模式（B）；`bpy` 非线程安全、后台线程改数据可崩溃（C，多家项目一致实践）。`--background` 模式 timers 不触发已本机实测（A，§8.3），且社区版 Issue #251 记录了同一坑导致 headless 命令全挂（C）——headless 场景必须走同步执行分支或独立子进程（如官方版 `_for_cli` 工具），不能指望 timers。

## 4. 开源项目比较（统一标准 4）

查询日期 2026-12-31；stars/版本为各来源标注日期数字（C），非实时 API。完整逐项字段（架构/通信/Blender 端/主线程/执行/内存/延迟/错误处理/可复用/许可证/缺陷）见 `projects.json`，下表为摘要。**五家内存与延迟均无可比官方基准，标 unknown，不编造。**

| 项目 | 维护者/stars | 许可证 | 工具面 | Blender 链路 | 认证 | 主线程 | 已知缺陷要点 |
|---|---|---|---|---|---|---|---|
| MCP for Blender（原 ahujasid/blender-mcp） | 个人社区；约 40,109（2026-12-20） | GPL-3.0-or-later（≥2.4.0；旧版 MIT） | 约 12–18，核心 `execute_blender_code`+`get_scene_info`+`look` | TCP 9876，累积至 JSON 可解析（无分帧） | **无** | 队列+timers 每 0.05 s 排空（C） | 无认证任意代码执行；headless timers 挂起（Issue #251）；工具无只读注解；仿冒包多 |
| Blender Lab MCP（官方） | Blender Lab；stars unknown | GPL-3.0-or-later | 26，代码执行+摘要+截图/渲染+文档检索 | TCP 9876，JSON+NUL 终止 | **无**（官方自述无防护，建议虚拟机，B） | unknown（未查源码细节） | 任意代码无沙箱；与社区版同端口同命令名易混；安装四件套；可选 HTTP 模式被审计点名 |
| blenderwright | 个人；297（2026-12-29） | MIT（2026-09 曾记录 AGPL，复用前复核） | 279 类型化+13 prompts，原始 Python 默认关 | TCP 9876，4 字节长度前缀，SO_KEEPALIVE | **HMAC-SHA256 签名+序号，token 不上线** | 队列+timers（C） | 仅 Blender 5.2 LTS（与 5.3.1 兼容 unknown）；279 工具清单体积大（D）；单人维护 |
| rust-blender-mcp | 个人；约 1,772–1,900（2026-12 下旬） | Apache-2.0 | 21 类型化，batch≤200，事务 undo/diff/rollback | unknown（未查桥协议） | unknown | unknown | 2026-12-03 才创建；自称快 20x/30x 口径不一致（C） |
| blender-open-mcp | 个人；128，最后活跃 2026-10-27 | MIT（含 AI 条款，读原文） | 约 19，自带 LLM 后端层（Ollama/LM Studio/llama.cpp/OpenAI 兼容） | TCP 9876 | 曾默认 0.0.0.0:8000 无认证 HTTP（C，当前默认 unknown） | unknown | 默认无认证历史问题；活跃度低；LLM 层与 MCP 分工重叠 |

关键读法：

- **生态已分化出三条路线**：任意代码派（社区版/官方版，灵活但危险）、类型化工具派（blenderwright 279 个、rust 版 21 个+事务）、本地模型派（open-mcp 把 LLM 后端塞进 server）。Blender Pilot 的「AI 理解 Blender 几万操作」定位更接近类型化+按需检索，而不是把任意 Python 当唯一接口——任意代码应是受控逃生舱，不是主通道（D，设计判断）。
- **许可证雷区**（B）：发布使用 bpy API 的插件/脚本须 GPL 兼容；Blender 外部进程若不用 Blender 源码/API 可自选许可证。社区版 2.4.0 起转 GPL-3.0-or-later，抄其新代码即被 GPL 传染；blenderwright MIT、rust 版 Apache-2.0 对外部进程友好，但其 Blender 内插件部分仍受 Blender GPL 口径约束。本报告示例均为独立重写，未复制任何项目代码。
- **端口 9876 已成事实标准也成冲突源**：五家默认同端口，任意两家不能同开；Blender Pilot 应选不同端口或 Unix socket/命名管道并支持多实例 tag（rust 系同类项目已有 `--tag` 先例，C）。

## 5. 最小可运行 Python 示例（统一标准 5）

均在 `05_MCP_System/` 并已复制到 `../examples/`（05_ 前缀）：

| 文件 | 内容 | 验证状态 |
|---|---|---|
| `05_minimal_mcp_server.py` | 官方 SDK FastMCP 最小 server：ping/scene_summary（按需字段）/move_object（类型化）/scene_delta（增量）+ 1 resource + 1 prompt，stdio | A：SDK 1.30.0 实测 list/call |
| `05_minimal_mcp_client_bench.py` | ClientSession 起 server 并计时 initialize/tools/list/tools/call | A：已运行出数（§8.2） |
| `05_transport_bench.py` | TCP newline/长度前缀、Unix socket、stdio 子进程往返 + JSON 编解码计时 | A：已运行出数（§8.1） |
| `05_blender_bridge_addon.py` | Blender 端骨架：127.0.0.1 签名 TCP（HMAC+序号）、长度前缀、队列+timers 主线程执行、白名单指令、增量回包、帧/队列上限 | A：语法检查 + Blender 5.3.1 headless 导入并直调 `_execute`（ping/摘要正常、exec 被拒）；**GUI 联调未做，GUI 行为为 D** |
| `05_blender_scene_size_bench.py` | Blender 内场景序列化体积/耗时 + background timers 检查 | A：已运行出数（§8.3） |

## 6. 已知限制与常见错误（统一标准 6）

1. **stdio 污染**：server 往 stdout 打日志/print 即破坏 JSON-RPC 分帧；日志走 stderr，FastMCP `log_level` 默认 INFO 须调低（A/B）。
2. **无分帧裸 socket**：社区版「累积字节直到 JSON 可解析」在粘包/半包/大回包下脆弱且无法预知长度设上限；长度前缀（blenderwright）或 newline（规范对自定义字节流传输的建议，B）才是正道。
3. **timers 轮询延迟地板**：社区版 0.05 s 排空意味着指令平均多等约 25 ms（D 推断，未实测其 GUI）；轮询太密又烧空闲 CPU。解法：有活时短间隔、空闲时长间隔（示例骨架 10/50 ms 自适应），或 modal operator 事件驱动（04 模块议题）。
4. **headless timers 不触发**（A+C）：`blender -b` 无事件循环，队列模式全挂；须 `bpy.app.background` 分支同步执行或子进程隔离。
5. **后台线程碰 bpy**：崩溃/数据损坏（B/C）；网络线程只许收发与入队。
6. **主线程长任务卡死 UI**：渲染/大网格操作在 timers 回调里同步跑会冻结界面；须分片预算（如每 tick ≤8 ms）、长任务移子进程、进度/取消通道。MCP 侧超时各家 120–300 s（C），但用户体感在 100 ms 级就已判定卡死——超时设置救不了体验。
7. **无认证本地 socket = 本机代码执行后门**（C）：绑 127.0.0.1 只挡远程，挡不住本机其他程序/浏览器 DNS rebinding 类攻击；Streamable HTTP 规范要求校验 Origin、本地只绑 127.0.0.1（B）。token 文件+HMAC 是已验证可行的补法（C）。
8. **任意代码执行的回滚缺失**：`exec` 中途失败留下半成品场景；rust 版的事务（一步 undo+diff+失败 rollback）是目前唯一系统解法（C），但崩溃/文件导出不在保护内。
9. **tools/list 体积**：工具越多清单越大、每会话都进模型上下文；279 工具的清单字节数 unknown（未实测），但本机 4 工具清单已 1,603 字节（A），线性外推 279 工具为百 KB 级（D）。工具面要分级暴露/按需检索，不能全量常驻。
10. **版本撞名与端口冲突**：`blender-mcp` 命令既是官方版入口又是社区版旧包名（C）；9876 五家共用。安装/排障文档必须写清是哪一家。
11. **SDK 重量**：导入约 2.5 s、RSS 约 53.6 MB（A，本机环境）；`uvx` 冷启动还要叠加下载/解包。常驻进程摊薄后可接受，塞进 Blender 进程内不可接受。
12. **协议版本漂移**：2026-07-28 无状态修订与 legacy 握手不兼容面（C）；钉 SDK 大版本、协商失败要给出可读错误，不要静默挂起。

## 7. 机器可读 JSON（统一标准 7）

- `projects.json`：五项目逐项比较（架构/传输/主线程/执行/内存/延迟/错误处理/认证/可复用/许可证/缺陷）+ 证据等级 + 查询日期，unknown 显式标注。
- `experiment_results.json`：三组实测合并原始数据；分项原始文件 `transport_bench.json`、`mcp_sdk_bench.json`、`blender_scene_bench.json`。

## 8. 实验结果（统一标准 8，全部 A）

环境：Linux 云 VM（共享 CPU，load 约 1.1–1.4），Python 3.12.3，Blender 5.3.1 headless，mcp SDK 1.30.0。p95 受调度噪声影响大（SDK 组 p95 约 62–68 ms 与中位数差 30 倍，判断为环境噪声而非协议特性），**以中位数为准**；绝对值换到用户本机只会更好，量级关系可迁移。

### 8.1 裸传输往返（echo，JSON-RPC 形载荷）

| 通道 | 200 B 中位 | 10 KB 中位 | 100 KB 中位 |
|---|---|---|---|
| stdio 子进程 newline | **0.026 ms** | 0.073 ms | 0.559 ms |
| Unix socket newline | 0.043 ms | 0.069 ms | 0.411 ms |
| TCP newline | 0.058 ms | 0.085 ms | 0.446 ms |
| TCP 长度前缀 | 0.065 ms | 0.080 ms | 0.337 ms |

JSON 编解码：200 B 约 0.005 ms/条；100 KB loads 0.86 ms、dumps 0.55 ms；1 MB loads 11.5 ms、dumps 15.0 ms——**大回包的编解码本身就能吃掉 50 ms 响应预算的大半**，再次指向增量回包。

### 8.2 MCP SDK（stdio，FastMCP 最小 server，4 工具）

- 拉起子进程+initialize：约 2,390 ms（其中 SDK 导入累计约 2.50 s 量级，为主要成分）。
- tools/list 中位 1.80 ms，清单 1,603 字节；tools/call ping 中位 2.00 ms；move_object 中位 2.66 ms。
- server 峰值 RSS 53,588 KB；协商协议版本 2025-11-25。
- 100 对象摘要回包 10,961 字节 vs 单对象查询/增量 177 字节（约 62 倍）。

即 SDK 层把 0.026 ms 的裸 stdio 变成约 2 ms（约 80 倍），但相对 LLM 秒级推理仍可忽略；相对「本地指令 <50 ms」目标（04 模块）则必须绕开 SDK+LLM 走本地直达（§9）。

### 8.3 Blender 内序列化与 timers（5.3.1 headless，共享空网格对象）

| 对象数 | 完整记录 | 摘要（type+loc） | 单对象增量 | move 指令信封 |
|---|---|---|---|---|
| 10 | 3,423 B / 0.35 ms | 493 B | 74 B | 120 B |
| 100 | 34,193 B / 2.35 ms | 4,893 B | 74 B | 120 B |
| 1000 | 342,313 B / 25.9 ms | 49,313 B / 4.45 ms | 74 B | 120 B |

- `bpy.app.timers.register(first_interval=0)` 在 `--background` 下注册成功但 0.5 s 内**未触发**（与社区版 Issue #251 一致）。
- 桥接骨架 headless 导入并直调执行：ping/场景摘要正常，未知 op（含 exec 类）被白名单拒绝。

未做实验（标 D，不冒充）：GUI Blender 中 timers 实际排队延迟、WebSocket/Streamable HTTP 往返、真实工程场景（带修改器/材质/动画）的摘要体积、各开源项目本体延迟/内存——均需 GUI 环境或逐家安装，留作未解决问题。

## 9. 两种架构与推荐（统一标准 10）

### 架构 A（推荐）：薄插件 + 外部 MCP Server + 本地直达

```
云端AI Host ─┐
本地AI Host ─┼─ MCP/stdio (或可选 Streamable HTTP) ─ 外部 MCP Server 进程 (Python SDK v1.x, 常驻)
             │                                            │  类型化工具面(分级暴露) / 场景缓存+版本号 / 事务账本
             │                                            │  签名本地通道: Unix socket(Win命名管道)或127.0.0.1 TCP
             │                                            │  长度前缀JSON, HMAC+序号, token文件
橙色对话框/语音/鼠标 ─ 本地指令直达(不经LLM) ────────────┤
                                                          v
                              Blender 内薄插件: 网络线程入队 -> timers主线程执行
                              白名单类型化指令 / 增量回包 / 帧与队列上限 / 执行预算分片
```

- **最轻量**：Blender 内只有 stdlib 代码（socket/queue/hmac/json），空闲零轮询烧 CPU（自适应间隔），内存增量 KB 级（D，待 GUI 实测）；重活（SDK、缓存、LLM 适配）全在外部进程，崩了不拖 Blender。
- **最低延迟**：常用指令（抬高/移动/撤销类）本地直达，路径为 UI→socket→timers，预算内可达 <50 ms（裸传输 0.03–0.07 ms + timers 等待为主要项，A+D）；AI 指令走 MCP，2 ms 级 SDK 开销相对 LLM 可忽略；batch 合并多步为一往返（借鉴 rust 版，C）。
- **兼容云端/本地 AI**：MCP 是唯一对外契约，Host 可换（云端 Claude/Codex、本地 llama.cpp/Ollama 前端如官方版示范，B/C）；本地模型弱工具调用时靠类型化小工具面+按需检索兜底。
- **不发完整场景**：server 侧维护场景缓存+版本号，`scene_summary(fields, query)` 按需下钻，变更回 delta+新版本；缓存失效时才全量摘要（49 KB/1000 对象量级，A），永不发完整记录（342 KB，A）。
- **只传变化**：每指令回 `changed` 集；server 用版本号做增量同步与断线后对账。
- **断线重连/任务恢复**：指令带幂等 ID+序号，server 账本记录已确认版本；重连后先 `ping(version)` 对账，缺口用 delta 补，未确认指令按幂等 ID 重发或回滚到事务点（undo 步）。Blender 崩溃则靠 .blend 自动保存+账本重放未落盘指令（D，须与 04 模块回滚设计合并）。
- **权限限制**：默认无 `execute_python`；逃生舱须用户显式开启、每会话确认、带超时与 undo 事务包裹、禁止文件/网络类调用的 denylist 只是减速带不是沙箱（官方自述同理，B）——真隔离只能靠子进程 background Blender（如官方 `_for_cli`）或虚拟机。
- **防卡死**：帧上限 1 MiB、队列上限、主线程每 tick 执行预算、长任务子进程化、网络线程永不碰 bpy、超时回错误不挂死（骨架已实现前四项）。

### 架构 B（备选）：插件内嵌 MCP Server（Streamable HTTP）

Blender 插件内直接跑 MCP Server（HTTP 绑 127.0.0.1，Host 以 Streamable HTTP 连接），省一个外部进程、单包分发。

- 代价：SDK 导入约 2.5 s 与约 53.6 MB RSS 进 Blender 进程（A），违反极低内存/极快启动目标；Blender 自带 Python 装第三方依赖 awkward（C，同类项目自述）；HTTP 面引入 Origin/DNS rebinding 防护义务（B）；AI Host 多数偏好 stdio 拉起 server，HTTP 需用户手动配 URL+鉴权。
- 适用：仅当分发形态强制单进程、且接受内存代价时。或作为架构 A 的可选远程入口放在**外部 server** 上（不开在插件里），供云端 Host 直连——此时必须加 OAuth/令牌鉴权与 Origin 校验（B）。

**推荐 A，理由**：五家现存实现全部收敛到 A 的拓扑（C），实测数据证明重组件（SDK）必须在 Blender 外（A），而 A 的每个弱点（多进程、端口管理）都有已验证补法（token 文件、tag 多实例、常驻摊薄启动）。B 的唯一优势是少一个进程，换来的内存/启动/安全代价与项目目标正面冲突。

传输选型小结：MCP 层 stdio 为主（规范建议客户端应支持，B）、Streamable HTTP 为可选远程；Blender 链路层 Unix socket/命名管道优先（无端口冲突、文件权限即认证一层），TCP loopback 为跨平台兜底；WebSocket 无优势（多一层握手/分帧，Blender 内无现成服务端库），不推荐（D）。

## 10. 未解决问题（统一标准 9）

1. GUI Blender 中 timers 排队延迟实测（不同间隔/帧率下指令入队到执行的分布）——需 GUI 环境，本机 headless 做不了。
2. 场景缓存失效信号：用户手动改场景后 server 缓存如何感知？`bpy.app.handlers.depsgraph_update_post` / msgbus 的开销与粒度未测（与 04 模块合并）。
3. 工具面分级暴露的具体协议：tools/list 全量 vs 检索式（先给目录工具再按需展开）对本地小模型的成功率影响 unknown。
4. 事务/回滚与 undo 栈的精确语义：多步 AI 指令合并为一步 undo、失败 rollback 到哪、与用户手动操作交错时怎么办（04 模块主责，本模块只定账本字段）。
5. blenderwright 与 Blender 5.3.1 的兼容性、其 279 工具清单实际字节数；rust 版桥协议与认证细节——未安装实测，均为 unknown。
6. MCP 2026-07-28 无状态修订下 Python SDK v2 的稳定性与迁移成本；何时从 v1.x 切换。
7. Windows 命名管道 vs TCP 的权限模型差异（token 文件 ACL）；多 Blender 实例 tag 的发现机制。
8. 截图/视口回包（look 类工具）的体积与频率预算：图像回包远大于 JSON 增量，压缩/降采样策略未定。
9. 语音/鼠标圈选的区域数据（03 模块）如何编码进工具参数而不爆体积——需跨模块定 schema。
10. 许可证最终形态：插件 GPL-3.0-or-later 与外部 server 自选许可证的边界，须法律确认（本报告非法律意见）。

## 附：证据等级分布

- **A（实测）**：裸传输四通道往返、JSON 编解码、SDK initialize/tools/list/tools/call 延迟与清单体积、SDK 导入时间与 RSS、Blender 内三档场景序列化体积/耗时、background timers 不触发、桥接骨架 headless 导入与白名单拒绝。
- **B（官方）**：MCP 架构/传输规范、Python SDK 文档与调用链、Blender Lab 官方页与仓库、timers 源码与官方 queue 示例、Blender GPL 口径。
- **C（第三方）**：五项目 stars/许可证/架构/缺陷（多来源交叉，标注日期）、社区版队列+0.05 s timers 与 Issue #251、blenderwright HMAC 设计、rust 版事务与速度宣称、协议 2026-07-28 修订动态。
- **D（推断）**：timers 轮询平均等待、279 工具清单体积外推、架构 A 内存增量 KB 级、断线重放恢复完整语义、WebSocket 不推荐判断。均已在文中标明，未冒充验证。
