# 03 鼠标与三维空间体系 — 研究报告

> Blender Pilot 第一阶段资料采集 · 03 模块
> 环境：Blender 5.3.1（hash 6dba84d904e6）headless、无显示器、无 GPU；AMD EPYC 9D64，4 核可见，与其他任务共享 CPU（loadavg 约 1.3），所有耗时为本机实测、非独占环境，绝对值仅供量级判断。
> 证据等级：A 实测（有脚本+输出）/ B 官方文档或源码 / C 第三方 / D 推断未验证。

## 核心结论（先说账）

1. **圈选主链路在纯 Python 插件内可做，不需要改 Blender 源码**（A/B）：鼠标轨迹（区域像素坐标）→ 用 `rv3d.perspective_matrix` 把顶点投影到屏幕（numpy 向量化）→ 点在多边形内判定 → 法线背面剔除 → BVH `ray_cast` 遮挡复核 → 存三维索引集。
2. **不做背面剔除，误选率约 61%**（A，四档一致 60.7%–61.1%）：套索在屏幕上圈住的点里，背面点比正面点还多（背面投影面积更大）。背面剔除（法线·视线方向 > 0）是零成本的一步向量运算，必须做。
3. **numpy 向量化 vs 纯 Python 循环差约 130–195 倍**（A）。纯 Python 在 10 万顶点已需 3.1 秒，不可用；numpy 在 100 万顶点圈选判定约 160ms、投影+判定合计约 193ms。
4. **BVH 遮挡判定准确但逐点射线贵**（A）：正面选中点抽样 2000 个，误杀率 0%；背面点抽样 500 个，拦截率 100%。但每条射线 10–30µs，100 万网格正面选中 11.9 万点全量复核外推约 2.1 秒。结论：遮挡复核应抽样/分层（先法线剔除已解决同物体背面，BVH 只需处理跨物体遮挡与凹陷自遮挡），不能逐点全量。
5. **BVH/KDTree 构建是主要成本且内存大**（A）：100 万面 BVH 构建约 1.96 秒、RSS 增量约 311MB（含 evaluated mesh 副本）；KDTree 构建 1.13 秒（逐点 insert 的 Python 循环，无批量接口）。两者都必须缓存、按网格版本失效，不能每次圈选重建。
6. **拓扑变化后裸顶点索引不可信**（A）：删除一半顶点后，保存的区域索引 48% 越界、剩余 100% 指向错误顶点。区域必须带校验（顶点数+坐标指纹）或持久 ID 属性重映射；细分修改器下整数 ID 属性会被插值出大量重复值（7938 个 evaluated 顶点只有 482 个唯一 ID），不能当唯一键。
7. **GPU 深度缓冲方案本环境测不了**（A/D）：headless 下 `gpu` 模块未初始化直接报错，`gpu.init()` 直接 abort 进程（exit 134，见 `gpu_headless_probe.log`）。需要有显示器的机器实测。

---

## 1. 官方文档原始链接（B，2026-12-31 查证）

| 主题 | 链接 |
|---|---|
| bpy_extras.view3d_utils（2D↔3D 转换） | https://docs.blender.org/api/4.0/bpy_extras.view3d_utils.html |
| mathutils.bvhtree（BVHTree.ray_cast / FromObject） | https://docs.blender.org/api/dev/mathutils.bvhtree.html |
| mathutils.kdtree（KDTree.find / find_n / find_range） | https://docs.blender.org/api/4.5/mathutils.kdtree.html |
| bpy.types.Depsgraph（evaluated_get / to_mesh） | https://docs.blender.org/api/latest/bpy.types.Depsgraph.html |
| bpy.types.Scene.ray_cast（世界空间、跨物体最近命中） | https://docs.blender.org/api/current/bpy.types.Scene.html |
| bpy.types.Object.ray_cast（物体空间、evaluated 几何） | https://docs.blender.org/api/3.2/bpy.types.Object.html |
| bpy.types.RegionView3D（view_matrix / window_matrix / perspective_matrix） | https://docs.blender.org/api/4.2/bpy.types.RegionView3D.html |

注：查证时搜索引擎未返回 5.3 版对应页，上表为可达的官方版本页；函数签名已用本地 5.3.1 实机探针核对一致（A，见 §3）。

## 2. Blender 源码对应路径（B）

| 功能 | 源码路径 |
|---|---|
| 2D↔3D 转换（Python，随发行包） | `release/scripts/modules/bpy_extras/view3d_utils.py`（本地 5.3.1 发行包内已逐行核对，GPL-2.0-or-later） |
| 套索点/边在多边形内判定（原生选择用） | `source/blender/blenlib/BLI_lasso_2d.h`（`BLI_lasso_is_point_inside` / `BLI_lasso_is_edge_inside` / `BLI_lasso_boundbox`） |
| 视口选择操作符（lasso/circle/box/pick） | `source/blender/editors/space_view3d/view3d_select.cc` |
| BVH Python 绑定 | `source/blender/python/mathutils/mathutils_bvhtree.c` |
| KDTree Python 绑定 | `source/blender/python/mathutils/mathutils_kdtree.c` |
| Scene.ray_cast RNA 实现（内部走 snap 系统） | `source/blender/makesrna/intern/rna_scene_api.c`（`rna_Scene_ray_cast` → `ED_transform_snap_object_project_ray_ex`） |
| RegionView3D 矩阵结构 | `source/blender/makesdna/DNA_view3d_types.h`；矩阵更新 `source/blender/editors/space_view3d/view3d_draw.cc`（`ED_view3d_update_viewmat`，persmat = winmat × viewmat） |
| GPU 深度拾取（原生 pick 用） | `source/blender/gpu/`（GPU_select；深度缓冲读回+缓存，见 §6） |

## 3. 核心类/函数与调用关系（A/B）

```
鼠标事件 (event.mouse_region_x/y)                [02 模块: Modal Operator 捕获]
  └─ 套索轨迹点列 (区域像素坐标)
       │
       ├─ 投影: rv3d.perspective_matrix (window_matrix @ view_matrix, 只读)
       │     单点: bpy_extras.view3d_utils.location_3d_to_region_2d(region, rv3d, coord)
       │     批量: numpy 矩阵乘法 (本模块实测路线, 单点函数逐点调用不可用)
       ├─ 逆投影/射线: region_2d_to_origin_3d(region, rv3d, coord)
       │              region_2d_to_vector_3d(region, rv3d, coord)
       │              region_2d_to_location_3d(region, rv3d, coord, depth_location)
       │
       ├─ 几何数据: depsgraph = context.evaluated_depsgraph_get()
       │     obj_eval = obj.evaluated_get(depsgraph)   # 修改器后网格
       │     mesh = obj_eval.to_mesh() ... obj_eval.to_mesh_clear()  # 必须释放
       │     mesh.vertices.foreach_get("co"/"normal", numpy_array)  # 批量读
       │
       ├─ 圈内判定: bbox 预筛 → 点在多边形内 (numpy 射线法; 原生等价物 BLI_lasso_is_point_inside)
       ├─ 背面剔除: dot(vertex_normal_world, cam_pos - vert_pos) > 0
       ├─ 遮挡复核: mathutils.bvhtree.BVHTree.FromObject(obj, depsgraph).ray_cast(origin, dir, dist)
       │            跨物体: scene.ray_cast(depsgraph, origin, direction) → 最近命中物体
       ├─ 邻域/对称: mathutils.kdtree.KDTree(n).insert(co, i) → balance() → find/find_n/find_range
       └─ 区域保存: (object, vert_indices, weights, 保存时 vert_count + 坐标指纹)
```

实机核对（A，Blender 5.3.1 headless 探针）：
- `BVHTree` 方法：`FromBMesh / FromObject / FromPolygons / find_nearest / find_nearest_range / overlap / ray_cast`。注意**没有 FromMesh**；`FromObject(obj, depsgraph, deform=True, cage=False, epsilon=0.0)` 建的是**物体局部空间**的树，射线原点/方向必须先变换到局部空间。
- `KDTree(size, dimensions=3)`，5.3 支持 `dimensions=2`（可建屏幕空间 2D 树，A 实测可构造）；`balance()` 后才能 find；insert 是逐点 Python 调用、无批量接口。
- `view3d_utils` 四个函数签名与文档一致；headless 下 `context.region`/`space_data` 为 None，用伪造 region/rv3d 对象核对公式：投影误差 3.2e-05 px，逆投影射线方向与指向目标点方向点积 = 1.0（A，`functional_03.json: view3d_utils_fake_context`）。真实视口矩阵行为仍需有显示器环境验证（D）。
- 坐标系：`mesh.vertices` 坐标为物体局部；世界坐标 = `obj.matrix_world @ co`；法线世界方向需用逆转置（`matrix_world.inverted().transposed().to_3x3()`）并归一化，非均匀缩放时直接乘 matrix_world 会错（B，通用数学事实；本实验物体无变换，未实测非均匀缩放，标 D）。

## 4. 可复用开源项目与许可证（C，2026-12-31 查证）

| 项目 | 地址 | 许可证 | 与本模块关系 |
|---|---|---|---|
| Blender 本体（含 BLI_lasso_2d、view3d_select） | projects.blender.org | GPL-2.0-or-later | 原生套索/深度拾取实现；插件形态下可参考算法，C 代码不可直接调用 |
| trimesh | https://github.com/mikedh/trimesh | MIT | 纯 Python+NumPy 三角网格射线/邻近查询；Blender 内已有 BVH，无需引入，作备选/离线分析 |
| Shapely | https://github.com/shapely/shapely | BSD-3-Clause（底层 GEOS 为 LGPL-2.1） | 平面几何 contains 向量化判定；需额外安装，本模块 numpy 射线法已够用，不推荐引入 |
| Patchmind（Blender 插件） | https://github.com/onuncapca1973/patchmind-free-api-for-blender | GPL-3.0 | 同类产品形态参考：视口画区→ray cast 投影到可见面→per-face mask；证明路线可行（C，未审其代码质量） |

结论：核心能力 Blender 内置齐全（BVH/KDTree/numpy 随发行包），**不需要新增第三方依赖**（A/B）。

## 5. 最小可运行 Python 示例（A）

`example_lasso_minimal.py`（副本 `examples/03_example_lasso_minimal.py`）：投影 + 套索判定 + 背面剔除 + BVH 遮挡 + 区域保存，headless 实跑输出：

```
EXAMPLE verts=8066 inside=2364 front=905 visible=905
EXAMPLE region_center=[0.1898, 0.1141, 0.9214]
EXAMPLE region_bbox_min=[-0.2015, -0.3023, 0.3369] max=[0.901, 0.5549, 1.0]
EXAMPLE region_saved_indices=905
```

## 6. 已知限制与常见错误

| # | 限制/错误 | 证据 | 说明 |
|---|---|---|---|
| 1 | 忘记背面剔除 → 约 61% 误选 | A | 屏幕圈选天然包含背面投影；法线剔除零成本必做 |
| 2 | 面绕序反了 → 法线朝内，正面/背面整体互换 | A | 本实验第一版即踩中：正面遮挡率测出 99%、背面 0%，反查发现绕序错误。真实网格法线不一致时同理，区域结果会系统性反转，需法线一致性检查 |
| 3 | BVH 是物体局部空间 | A/B | 物体有位移/旋转/缩放时，世界射线必须用 `matrix_world.inverted()` 变换原点、方向（方向勿平移、需归一化）；多物体逐个 BVH 复核成本叠加 |
| 4 | 单物体 BVH 看不见其他物体的遮挡 | A | 实测：后球单独 BVH 命中 489 条射线，场景级 `scene.ray_cast` 中后球只剩 125 条（其余被前球挡）。跨物体遮挡必须用 scene.ray_cast 或合并复核 |
| 5 | `scene.ray_cast` 只返回最近命中 | A/B | 适合"这条射线打中谁"，不适合一次拿全部层叠；且内部走 snap 系统，逐点调用成本未单独测（41×41=1681 条共 16.9ms，约 10µs/条，A） |
| 6 | KDTree/BVH 无增量更新 | A/B | 网格改动后只能整树重建；100 万级重建 1–2 秒，必须缓存+版本失效（见 §10） |
| 7 | `to_mesh()` 不释放漏内存 | B | 官方文档要求配对 `to_mesh_clear()`；evaluated mesh 是副本，大网格一份约百 MB 量级 |
| 8 | 整数 ID 属性经细分被插值 | A | 7938 顶点仅 482 个唯一值；持久 ID 只能用于未改拓扑的映射，细分/重拓扑后需按最近点/重心重映射 |
| 9 | 拓扑变化后索引失效 | A | 删一半顶点：48% 越界、剩余 100% 错位。裸索引保存区域是定时炸弹 |
| 10 | GPU 深度缓冲 headless 不可用 | A | `gpu.platform.backend_type_get()` 抛 SystemError；`gpu.init()` 直接 abort（exit 134）。原生 GPU 拾取（GPU_select）读深度缓冲、性能依赖 glReadPixels 且有缓存机制（B，源码提交说明），Python 层无公开深度缓冲读取 API（B/D，未找到官方 Python 接口） |
| 11 | 套索简化掉点改变结果 | A | 48 点抽稀到 16 点：判定快约 2.2 倍，但结果对称差约 5.6%。简化须用误差受控算法（如 Douglas-Peucker 限像素误差），不能等距抽点 |
| 12 | 屏幕分桶在候选占比高时不划算 | A | 套索 bbox 覆盖 45% 顶点时分桶查询（223ms）比全遍历 bbox+判定（159ms）还慢；小套索（r40、候选 2.7%）时仅略快（1.99ms vs 2.20ms，10 万顶点）。瓶颈是候选点判定本身，分桶只省 bbox 扫描 |
| 13 | 正交视图逆投影原点不唯一 | B | `region_2d_to_origin_3d` 文档明确警告 far clip 很大时数值精度问题，提供 `clamp` 参数 |
| 14 | 曲率无现成 API | A/D | Laplacian 邻居质心偏移可作相对曲率（10k 球 8.5ms，幅值均值 8.3e-04、中位数 8.9e-04，均匀球面近似恒定符合预期）；绝对曲率需 cotangent 权重归一化，未实现（D） |

## 7. 机器可读 JSON

- `benchmark_results_03.json`（副本 `benchmarks/03_benchmark_results.json`）：四档基准 + 功能实验合并。
- 分档原始：`bench_10000.json / bench_100000.json / bench_500000.json / bench_1000000.json`（副本在 `benchmarks/` 带 `03_` 前缀）。
- 功能实验：`functional_03.json`（副本 `benchmarks/03_functional_03.json`）。
- 脚本：`benchmark_03.py`（副本 `benchmarks/03_benchmark_script.py`）、`functional_tests_03.py`，均可复现重跑。

## 8. 性能实验结果（A）

方法：程序生成 UV 球（半径 1，外法线朝外），虚拟透视相机 (0,0,4) 看原点、fov_y=50°、1920×1080；48 点不规则闭合套索（半径约 150px、中心偏移 (90,60)px，圈中正面约 12% 顶点）；每档独立 Blender 进程；耗时为 3 次中位数（注明者除外）；内存为进程 RSS 增量。

### 8.1 四档主表（耗时 ms，内存 MB）

| 指标 | 1万 (10,100) | 10万 (100,172) | 50万 (500,556) | 100万 (1,001,000) |
|---|---:|---:|---:|---:|
| 网格构建（foreach_set） | 13.2 | 109.0 | 648.4 | 1251.4 |
| foreach_get 读坐标 | 0.56 | 5.57 | 30.2 | 56.9 |
| 投影到屏幕（numpy） | 0.37 | 2.20 | 36.4 | 33.7 |
| **套索判定 numpy（bbox+点在多边形）** | **2.27** | **16.0** | **81.6** | **159.5** |
| 套索判定纯 Python（同候选集） | 295.8 | 3105.8 | 15211.8* | 30713.4* |
| 16 点简化套索 numpy | 0.88 | 5.83 | 34.0 | 71.5 |
| 面圈内分类（all/any） | 0.69 | 6.38 | 32.9 | 90.7 |
| 边圈内分类 | 3.68 | 37.3 | 189.3 | 493.1 |
| 平滑权重（到套索边界距离+smoothstep） | 5.71 | 44.7 | 228.3 | 457.7 |
| BVH 构建（FromObject） | 7.3 | 80.4 | 1099.7 | 1958.3 |
| BVH ray_cast 每条 | 10.1µs | 30.0µs | 12.2µs | 17.6µs |
| 正面选中全量遮挡复核（外推） | 12.4 | 359.2 | 724.8 | 2091.3 |
| KDTree 构建（insert+balance） | 10.5 | 104.6 | 548.9 | 1133.1 |
| KDTree find_range r=0.3 | 0.68 (902个) | 9.0 (8,516个) | 58.2 (42,049个) | 586.5 (83,844个) |
| KDTree find_n(100) | 0.041 | 0.057 | 0.114 | 0.126 |
| 对称查询 1000 点（镜像找最近） | 1.96 | 3.45 | 5.71 | 5.92 |
| 屏幕分桶构建 / 查询 | 19.0 / 2.22 | 12.1 / 16.5 | 72.8 / 102.9 | 104.7 / 223.5 |
| RSS 增量：网格 / BVH / KDTree | 3.4 / 2.7 / 0.3 | 11.1 / 30.9 / 2.7 | 51.5 / 158.4 / 13.4 | 96.8 / 311.3 / 26.7 |
| RSS 总增量（全流程） | 12.5 | 103.1 | 415.4 | 730.2 |

\* 纯 Python 50万/100万档在 10 万候选抽样上实测（6.69s/6.76s）后按候选数线性外推，标 D 外推、非全量实测。其余均为实测。投影 50万档（36.4ms）高于 100万档（33.7ms）为共享 CPU 噪声，如实保留。

### 8.2 准确性

| 指标 | 结果（四档一致） |
|---|---|
| 套索内总点 / 正面 / 背面 | 如 100万档：305,730 / 118,860 / 186,870 |
| 不剔除背面误选率 | 60.7% / 61.0% / 61.1% / 61.1% |
| BVH 复核正面抽样（2000 点）误杀率 | 0%（四档） |
| BVH 复核背面抽样（500 点）拦截率 | 100%（四档） |
| numpy 与纯 Python 判定一致性 | 一致（四档抽样核对） |
| 屏幕分桶与全遍历结果一致性 | 一致（四档） |
| 16 点简化套索结果对称差 | 约 5.1%–5.6% |
| 对称镜像最近点距离（均值） | 约 0（球面对称精确；50万档 1.27e-03 因 rings/segs 不整除镜像点不落在顶点上） |

### 8.3 功能实验要点（A，`functional_03.json`）

- 多物体遮挡：41×41 射线网格，前球命中 489、后球 125、无命中 1067；只对后球建 BVH 则命中 489——单物体 BVH 会把被挡部分全算进来。
- 修改器：细分 2 级 482→7,938 顶点，evaluated 获取约 133ms（小网格、含首次 depsgraph 求值）；`pilot_id` 属性与顶点组在 evaluated 网格中保留，但 ID 大量重复（见 §6-8）。纯位移修改器不改顶点数，索引一一对应。
- 区域保存：只移动顶点时索引仍有效、位移可测（均值 0.1000，与施加值一致）；删拓扑后索引全毁（见 §6-9）。
- 小套索分桶：10 万顶点 r40 套索候选 2,677 点，全遍历 2.20ms vs 分桶查询 1.99ms——分桶收益有限（见 §6-12）。
- GPU：headless 不可用（见 §6-10）。

### 8.4 重点问题逐条回答

1. **正面不误选背面**：法线背面剔除（A，误选 61%→同物体背面全除）+ BVH 遮挡复核处理凹陷/自遮挡（A，抽样误杀 0%）。
2. **多物体遮挡**：逐物体圈选后，用 `scene.ray_cast` 对候选点复核最近命中物体是否为本物体（A 验证其返回最近命中；全量成本约 10µs/点量级，需抽样或只复核边界/可疑点，策略为 D）。
3. **高密度网格**：numpy 向量化是底线（A）；100 万顶点单次圈选约 193ms（投影+判定），交互预览可降采样/用 evaluated 低模代理（D，未实测代理误差）。
4. **区域保存供连续指令**：存三维索引集+权重+校验指纹（A 验证移动后有效、拓扑变化后可检出失效）；同时可写顶点组/属性落盘（A 验证 evaluated 中保留）。
5. **视角变化后保持区域**：区域是三维集合、与屏幕无关，构造性成立（D 设计）；新视角下"是否仍可见"是另一个问题，需重做背面/遮挡判定。
6. **避免每次遍历全部顶点**：实测结论反直觉——numpy 全遍历 bbox 扫描本身很便宜（100 万档判定总共 159ms 且大头在候选判定），屏幕分桶收益有限甚至为负（A）。真正的省法是缓存投影结果（视角不变时多次圈选复用）、缓存 BVH/KDTree、只对候选做判定。视角变化才重投影（D 策略，投影成本已实测）。
7. **修改器/变形后网格**：一律走 depsgraph evaluated mesh（A/B）；注意 evaluated 索引与原始网格索引不是一回事，区域最终要落回原始网格编辑时需映射（细分场景映射不唯一，A）。
8. **拓扑变化后有效性判断**：保存时记录顶点数+区域坐标指纹（中心/bbox/抽样坐标），使用前比对；不一致则判定失效并提示重圈或按最近点重映射（A 验证失效可检出；重映射精度 D 未测）。

## 9. 未解决问题

1. GPU 深度缓冲/原生 GPU 拾取在真实视口的性能与 Python 可达性——需有显示器+GPU 的机器实测（D）。
2. 真实视口中 `rv3d.perspective_matrix` 与鼠标事件坐标的对齐（HiDPI 缩放、区域偏移）——headless 只能核公式（D）。
3. 凹陷/自遮挡复杂网格（非凸、薄壳、双面材质）下法线剔除+抽样 BVH 的漏选率——本实验为凸球面（D，需真实模型测）。
4. 非均匀缩放/负缩放物体下法线与 BVH 射线变换的正确性（D，未实测）。
5. evaluated→原始网格区域映射（细分/几何节点后）在编辑语义下的可接受误差与重映射算法（D）。
6. 100 万级网格 BVH 311MB RSS 增量中 evaluated 副本与树本身各占多少、能否用 `FromPolygons`+共享坐标降低（D，未拆分）。
7. 圈选实时预览（鼠标拖动中每帧更新）在 50 万+网格的帧预算：单次判定 82–160ms 已超 60fps 帧时，需增量/降采样策略实测（D）。
8. 套索自交（画出 8 字形）时点在多边形规则（奇偶 vs 非零环绕）的产品定义（D，需用户拍板语义）。
9. 对称区域在非严格对称模型（真实角色）上的容差与配对策略（D）。

## 10. 推荐路线及备选

**推荐（纯 Python 插件内实现，全部有 A/B 支撑）：**

```
鼠标轨迹 → 误差受控简化(限像素误差) → 缓存投影坐标(视角/网格版本不变则复用)
→ bbox 预筛 + numpy 点在多边形 → 法线背面剔除
→ 遮挡复核: 同物体靠法线已够; 跨物体/凹陷用 scene.ray_cast 抽样+边界点复核
→ 区域 = {object, indices, weights(边界距离 smoothstep), vert_count, 坐标指纹}
→ BVH/KDTree 按 (object, 网格版本) 缓存, 拓扑变化失效重建
```

- 平滑权重用屏幕距离（实测 100 万档选中 11.9 万点约 458ms，偏贵；可改三维距离+KDTree 或只对边界带计算，D 优化方向）。
- 边分类比面分类贵约 5 倍（100 万档 493ms vs 91ms，A），优先由面/顶点推导边集而非单独遍历全部边（D）。

**备选 A：原生选择操作符**（`bpy.ops.view3d.select_lasso` 等，B）：借 Blender 自己的套索（含 GPU 拾取与 X-Ray 语义），但结果只落到选择状态、拿不到权重/区域数据结构，且依赖编辑模式与上下文；适合做"快速粗选"兜底，不适合做区域数据主链路（D 判断，未实测其 headless 行为——无视口时大概率 poll 失败）。

**备选 B：GPU 深度/ID 缓冲读回**（D）：理论上最快且天然处理遮挡，但 Python 层无公开深度读取 API、headless 不可用、需自绘离屏缓冲；仅在真实视口实测证明 numpy 路线帧率不够时再考虑。

**备选 C：trimesh/Shapely 外部库**（C）：能力与内置 BVH/numpy 重叠，引入安装与许可证（GEOS LGPL）成本，不推荐。

---

## 证据等级分布

- **A 实测**：四档性能表全部数字、背面误选率、BVH 遮挡准确率、多物体遮挡、修改器 evaluated/属性插值、拓扑失效、view3d_utils 公式核对、GPU headless 不可用、最小示例输出。
- **B 官方文档/源码**：API 签名与语义、源码路径、原生套索/GPU 拾取实现方式、正交视图警告、to_mesh 释放要求。
- **C 第三方**：trimesh/Shapely/Patchmind 许可证与定位。
- **D 推断**：GPU 方案性能、真实视口对齐、复杂网格漏选率、区域重映射、预览帧预算策略、备选路线取舍判断。报告中均已逐项标注，未与实测混写。

## 文件清单

| 文件 | 说明 |
|---|---|
| `report.md` | 本报告 |
| `benchmark_03.py` | 四档基准脚本（可复现） |
| `functional_tests_03.py` | 功能实验脚本 |
| `example_lasso_minimal.py` | 最小示例（副本 `examples/03_example_lasso_minimal.py`） |
| `benchmark_results_03.json` | 合并结果（副本 `benchmarks/03_benchmark_results.json`） |
| `bench_*.json` / `functional_03.json` | 原始输出（副本在 `benchmarks/` 带 `03_` 前缀） |
| `gpu_headless_probe.log` | gpu.init() headless abort 原始日志 |
| `func_raw.log` | 功能实验原始输出 |
