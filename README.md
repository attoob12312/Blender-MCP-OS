# Blender Pilot 第一阶段基础技术资料采集

日期：2026-12-31。Blender 版本：5.3.1（最新稳定版，build hash 6dba84d904e6，headless 实测）。
任务书原文：`task-spec.md`（末尾截断于「代码、函数名称、」，后续内容待用户补发，未自行编造）。
本阶段只做研究与最小可行性实验，未开发完整产品，未扩展五模块之外内容。

证据等级：A 实际运行验证 / B 官方文档或源码 / C 第三方 / D 理论推断。禁止推断写成验证。
实测环境说明：云端 Linux x86_64、headless 无显示器、共享 CPU（各模块基准并行，load 约 1.3–2.5），绝对耗时偏慢，量级可信；GUI 相关结论均标未验证。

## 目录

```
Blender-Pilot-Research/
├── 00_README.md                  本文件
├── task-spec.md                  任务书原文存档（截断注明）
├── 01_Operation_System/          底层操作体系：report.md + 意向解析报告.md + 探针脚本/结果
├── 02_Interface_System/          原生界面体系：report.md + interface_capabilities.json + 最小示例
├── 03_Spatial_System/            鼠标与三维空间：report.md + 四档网格基准脚本/JSON
├── 04_Execution_System/          实时执行体系：report.md + 队列/增量回滚示例 + 三组基准
├── 05_MCP_System/                MCP 与 AI 通信：report.md + 五项目比较 JSON + 实验数据
├── dictionaries/                 operators-5.3.1.json（2559 操作）+ 统计 JSON
├── examples/                     各模块最小示例副本（01–05 前缀）
├── benchmarks/                   03/04 性能原始数据副本
├── references/                   链接索引 references.md
├── unresolved_issues.md          未解决清单汇总
└── architecture_recommendation.md 架构推荐汇总
```

## 五模块关键结论

### 01 底层操作体系
- 注册操作 **2559 个 / 78 类别**，不是几万（A）；几万在组合空间：类型 4113、RNA 属性槽 74561、修改器 83、约束 29、节点约 628（B）。
- 目录可全自动抽取（A，`dictionaries/operators-5.3.1.json`）；所需模式/上下文/选中条件 RNA 不提供，标 unknown，poll 是黑盒（A/B）。
- 意图检索实测 6 条命令：直译关键词对 1 条，人工语义映射对 3 条、候选含答案分不清 2 条，加上下文过滤才全对（A）。缺的是目录之上三层：上下文条件、近义区分、回读验证。
- 抬胳膊/拉长皮直接写数据已跑通（A）；执行闭环踩坑：5.3 骨骼选择 API 变更、旋转方向语义、resize 支点不动返回成功——找到操作≠达成意图，必须回读几何验收（A）。

### 02 原生界面体系
- 最终界面主体可纯 Python 插件实现（A/B）：`screen_full_area(use_hide_panels=True)` 藏顶栏/状态栏/其余 area，`show_region_*` 藏次级 region，快照恢复；橙色悬浮框 draw handler 自绘；常驻 modal PASS_THROUGH 与原生鼠标共存。
- 硬骨头：自绘框中文 IME 组字无 Python API（A 枚举 Event 无 IME 字段），输入承接须借原生文本控件或系统辅助/改源码。
- 语音转文字必须外部进程（C/B），Blender 无内置 STT。
- 21 项能力逐项证据标注见 `02_Interface_System/interface_capabilities.json`。

### 03 鼠标与三维空间体系
- 圈选纯 Python 可做（A）：numpy 投影→点在多边形→法线背面剔除→BVH/scene.ray_cast 遮挡复核→存索引集+权重+指纹。
- 背面剔除是命门：不做误选率 61%，做了抽样复核正面误杀 0%、背面拦截 100%（A）。
- 100 万顶点投影+判定约 193ms（A）；BVH 构建 1.96s、RSS +311MB 必须缓存（A）；拓扑变化后裸索引全毁，区域须带指纹校验（A）。
- GPU 深度方案 headless 不可用（A，gpu.init abort），标 D 待有显示器实测。

### 04 实时执行体系
- 主线程提交正道：子线程入队 + `bpy.app.timers` 主线程 drain（B 官方示例 + A 队列实验）；headless 下 timers 永不触发（A），GUI 行为未验证。
- 写入口差 300 倍：100 万顶点 position 属性 foreach_set 约 1.1ms vs vertices.foreach_set 约 325ms（A），坐标读写必须走属性+numpy。
- 连续场景（抬高→再高→减半→恢复）增量快照 20B/点、参数化重放、恢复误差 0.0；100 万顶点单步 apply 中位数 4.75ms（A）。
- 合并撤销靠手动 undo_push 划界（A）；性能目标（<50ms 等）与实测严格分开，未冒充。

### 05 MCP 与 AI 通信体系
- 五家现有项目全部同构（C）：外部 MCP Server（stdio）+ 插件内 TCP socket + timers 回主线程；官方 Blender Lab MCP 确实存在（需 ≥5.1，GPL-3.0）。
- 安全默认只有 blenderwright 及格（HMAC 签名、原始 Python 默认关，C）；社区版 socket 无认证。
- 传输不是瓶颈：裸往返 0.026–0.065ms（A）；MCP SDK 拉起约 2.39s、RSS 约 53.6MB（A），不应进 Blender 进程。
- 场景增量同步差 4600 倍：1000 对象完整 342KB vs 单对象增量 74B（A）。
- 推荐架构 A：极薄插件（签名 socket+白名单类型化指令+增量回包）+ 外部 MCP Server（缓存/delta/幂等账本）。

## 怎么读

先读本文件和 `architecture_recommendation.md`，再按模块读 report.md；数字出处在各模块 JSON 与 benchmarks/。未解决问题汇总在 `unresolved_issues.md`，其中第一优先级是 Windows GUI 实测（IME 组字、timers 延迟、焦点模式表现）——本环境无显示器，这批结论全部未验证。
