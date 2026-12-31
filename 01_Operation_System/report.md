# 01 Blender 底层操作体系

> Blender 5.3.1（build hash 6dba84d904e6，2026-12-08 构建），headless 实测环境。
> 证据等级：A 实际运行验证 / B 官方文档或源码 / C 第三方 / D 理论推断。
> 本模块操作字典抽取与意图索引由并行 agent 完成（输出在 `~/workspace/tools/blender-intent/`，已复制到 `../dictionaries/`），本报告补齐架构研究并独立复核关键数字。

## 结论先行

1. **操作总数是 2559，不是几万**（A）。factory startup、background 模式下 `bpy.ops` 注册操作 2559 个、78 个类别，全部带英文说明。用户所说「几万个操作」在量级上对应的是另一本账：`bpy.types` 类型 4113 个、全部类型的 RNA 属性槽 74561 个、枚举项总数 2048136 个（A，见 stats-more）。AI 找操作的问题规模是「2559 个操作 + 7.4 万个属性槽」的组合空间。
2. **目录可全自动抽取**（A）：idname、label、description、参数名/类型/默认值/范围/枚举全部可从 RNA 反射拿到，字典已生成 `dictionaries/operators-5.3.1.json`（2.4MB，2559 条）。
3. **抽不到的是前置条件**（A/B）：所需模式、上下文依赖、选中条件在 RNA 里没有声明字段，`poll()` 是黑盒函数，只能运行时试探。字典中这些字段如实标 `unknown`。
4. **抬胳膊、拉长皮都不需要 bpy.ops**（A）：直接写数据（pose bone 旋转、顶点坐标）已实测跑通且可回滚。对 AI 后台执行，直接数据路径比操作符路径更可控。

## 1. 官方文档及原始链接（B）

- Operators (bpy.ops)：https://docs.blender.org/api/3.2/bpy.ops.html （注：检索到的官方 API 页版本较旧，poll/temp_override 机制与 5.3.1 实测一致；5.3 版 API 文档页未单独核到，标 B-）
- RNA 开发者文档：https://developer.blender.org/docs/features/core/rna/
- Blender 源码仓库：projects.blender.org（makesdna 示例文件：https://projects.blender.org/archive/blender-archive/raw/commit/f96bfde4a5ef3c3c0b2878dec3828a967fda86cc/source/blender/makesdna/intern/makesdna.c ）

## 2. 源码对应路径（B，依据开发者文档与源码结构）

| 体系 | 路径 |
|---|---|
| DNA 结构体定义 | `source/blender/makesdna/`（DNA_*.h，makesdna 工具生成 SDNA） |
| RNA 定义与反射 | `source/blender/makesrna/`（rna_*.cc，RNA_types.h / RNA_access.h / RNA_define.h） |
| 操作符实现 | `source/blender/editors/`（各编辑器子目录，如 mesh/、object/、armature/） |
| BMesh | `source/blender/bmesh/` |
| Python API 绑定 | `source/blender/python/`（bpy 绝大部分由 RNA 自动生成） |
| mathutils | `source/blender/python/mathutils/` 及 `source/blender/blenlib/` |
| 界面 Python 脚本 | `scripts/startup/bl_ui/` |

## 3. 核心类、函数与调用关系（B + A）

- **DNA**：.blend 文件的持久数据结构定义，makesdna 编译期扫描头文件生成 SDNA 自描述表，保证跨版本读写兼容（B）。
- **RNA**：DNA 之上的反射层，定义结构体/属性/函数及元数据（名称、说明、范围、回调）；`bpy` Python API 大部分由 RNA 自动生成；操作符的输入参数也在运行时用 RNA 定义（B，开发者文档原文）。这正是字典能自动抽取的原因（A 实测）。
- **bpy.ops**：操作符注册表访问路径。调用方式：关键字传参，位置参数控制执行上下文/撤销；返回 `{'FINISHED'}` 等状态集合而非业务返回值；上下文不对抛 RuntimeError，先用 `poll()` 避错（B；poll 行为 A 实测见下）。
- **bpy.types**：4113 个类型（A），含 Operator、Panel、Menu、Modifier（83 种）、Constraint（29 种）等子类注册入口。插件通过 `bpy.utils.register_class` 注册新操作，注册后即出现在 bpy.ops——**枚举结果取决于启用了哪些插件**（A：factory startup 下 export_scene 只有 2 个操作，io_scene_gltf2 等插件模块可见 13 个但未全部启用）。
- **bpy.data**：数据块集合（objects/meshes/armatures/materials…），绕过界面直接增删改的入口（A 实测建骨架、改顶点）。
- **bpy.context**：当前窗口/场景/活动对象/模式；`context.temp_override(**override)` 覆盖上下文成员执行操作（B；5.3.1 中可用性 A 实测为 True）。
- **BMesh**：编辑模式的网格拓扑结构（顶点/边/面/环边邻接），与 Mesh 数据块互转 `bmesh.from_mesh/to_mesh`（B）。
- **mathutils**：Vector/Matrix/Quaternion/Euler、BVHTree、KDTree（B；03 模块实测性能）。
- **模式切换**：`bpy.ops.object.mode_set(mode='EDIT'|'POSE'|'SCULPT'...)`，模式决定哪些操作 poll 通过（A：OBJECT 模式下 `mesh.extrude_region.poll()` 为 False，`object.select_all.poll()` 为 True）。
- **Python 与 C/C++**：bpy 调用经 RNA 回调进入 C/C++ 实现；操作符的 execute/poll 多为 C++，Python 插件操作符走同一注册表（B）。

## 4. 可复用开源项目与许可证（C）

- Blender 本体：GPL-2.0-or-later（源码 SPDX 标识，C/B）。
- 本模块字典抽取不依赖第三方项目，纯 bpy 反射（A）。

## 5. 最小可运行示例（A）

`probe_operation_system.py`（本目录，副本在 `../examples/01_probe_operation_system.py`），headless 实测输出 `probe_result.json`：

- 枚举：2559 操作 / 78 类别 / 全部有说明；参数总数 6523，平均 2.55 个/操作，936 个操作零参数，单操作参数最多 115 个。
- 类别分布前五：object 250、node 189、mesh 171、grease_pencil 124、wm 122。
- poll 实测：OBJECT 模式下 extrude_region poll=False、select_all poll=True。
- 抬胳膊底层路径：建 armature + upper_arm.L 骨，POSE 模式直接写 `pose_bones[].rotation_euler.z=1.0472`，回读一致。
- 拉长皮底层路径：25 顶点网格选 x≥0.3 的 10 个顶点 x×1.5，max_x 0.4→0.6；按保存的原始坐标回滚，max_x 回到 0.4。

## 6. 已知限制与常见错误

- **前置条件不可声明式获取**（A/B）：poll 是任意 C++/Python 代码，无元数据。AI 字典的 required_mode/context_dependency/selection_condition 只能标 unknown，运行时靠 poll() 试探 + 失败回滚，或靠人工/模型标注补齐（D：标注工作量未评估）。
- **枚举依赖插件启用状态**（A）：用户装了什么插件，操作集就变什么样；字典必须随环境重新抽取，不能写死。
- **操作无业务返回值**（B）：只返回状态集合，结果必须回读 bpy.data 验证。
- **INVOKE 类操作依赖界面事件**（B）：EXEC_DEFAULT 只跑 execute()；需要鼠标交互的操作 headless 下行为不同，AI 后台应避开或改走直接数据。
- **撤销支持不可自动判定**（unknown）：bl_options 含 UNDO 的操作可查，但字典当前未抽此字段，属可补项（D）。

## 7. 机器可读 JSON

- `../dictionaries/operators-5.3.1.json`：2559 条，字段含 idname/category/label/description/parameters 及 unknown 字段（required_mode、context_dependency、selection_condition、returns、undo_support）、blender_version、source、verification_status。
- `../dictionaries/stats-5.3.1.json`、`stats-more-5.3.1.json`：分布与量级统计。
- 本目录 `probe_result.json`：独立复核探针输出，数字与字典一致。

## 8. 可行性实验结果（A）

见第 5 节。另：意图检索实测（胳膊抬起来/皮拉长等命令命中候选）由并行 agent 在 `~/workspace/tools/blender-intent/` 完成，报告为该目录下意向解析报告，整合时引用其结论并注明方法边界（关键词映射非全自动理解）。

## 9. 未解决问题

1. poll 前置条件如何批量标注：逐操作在不同模式/选中状态下试探 poll 的覆盖率与成本未测（D）。
2. 2559 个操作中与人体/角色编辑真正相关的子集多大、语义标注（中文意图→操作）如何建与维护，未定。
3. 插件操作（Rigify、glTF 导出等）启用后操作集增量未测。
4. bl_options/undo 字段补抽未做。

## 10. 推荐路线及备选

- **推荐**：AI 后台执行以「直接数据修改」为主（pose bone、顶点、属性），bpy.ops 为辅（拓扑类复杂操作）；操作字典随 Blender 环境启动时自动重抽，poll 运行时试探，执行后回读验证，失败回滚（依据 A 实测两条路径均通）。
- **备选**：全 bpy.ops 路径——与用户界面操作一致、撤销栈天然，但上下文/模式/选中状态脆弱，headless 与 INVOKE 操作冲突（B/D）。
