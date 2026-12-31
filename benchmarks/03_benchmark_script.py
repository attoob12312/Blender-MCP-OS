# Blender Pilot 03 模块基准：圈选（lasso）相关性能，headless 实测
# 用法: blender -b --factory-startup -noaudio --python benchmark_03.py -- <target_verts> <out_json>
# 方法: 程序生成 UV 球网格(半径1) -> 虚拟透视相机投影到 1920x1080 -> 不规则闭合多边形(48点)
#       点在多边形内判定(numpy 向量化 vs 纯 Python) -> 法线背面剔除 -> BVH ray_cast 遮挡抽样
#       -> KDTree 邻域/对称查询 -> 屏幕网格分桶查询 -> 面/边圈内判定 -> 平滑权重
import bpy, sys, os, json, time, math, gc
import numpy as np
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

argv = sys.argv[sys.argv.index("--") + 1:]
TARGET = int(argv[0]); OUT = argv[1]

def rss_mb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024.0
    return -1.0

def timed(fn, repeat=1):
    ts = []
    r = None
    for _ in range(repeat):
        t0 = time.perf_counter(); r = fn(); ts.append(time.perf_counter() - t0)
    ts.sort()
    return r, ts[len(ts) // 2], ts

# 清空场景
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)
for me in list(bpy.data.meshes):
    bpy.data.meshes.remove(me)
gc.collect()
res = {"target_verts": TARGET, "blender": bpy.app.version_string,
       "numpy": np.__version__, "rss_start_mb": rss_mb()}

# ---- 生成 UV 球: rings x segs 约等于 TARGET ----
segs = int(math.sqrt(TARGET)); rings = max(2, TARGET // segs)
phi = np.linspace(0.0, math.pi, rings + 1, dtype=np.float64)
theta = np.linspace(0.0, 2 * math.pi, segs, endpoint=False, dtype=np.float64)
sp, cp = np.sin(phi), np.cos(phi)
coords = np.empty(((rings + 1) * segs, 3), dtype=np.float64)
coords[:, 0] = (sp[:, None] * np.cos(theta)[None, :]).ravel()
coords[:, 1] = (sp[:, None] * np.sin(theta)[None, :]).ravel()
coords[:, 2] = np.repeat(cp, segs)
N = len(coords); F = rings * segs
ii = np.arange(rings)[:, None]; jj = np.arange(segs)[None, :]
a = (ii * segs + jj).ravel(); b = (ii * segs + (jj + 1) % segs).ravel()
c = ((ii + 1) * segs + (jj + 1) % segs).ravel(); d = ((ii + 1) * segs + jj).ravel()
loops_idx = np.stack([a, d, c, b], axis=1).ravel().astype(np.int32)  # 绕序使外法线朝外
res.update({"verts": int(N), "faces": int(F), "rings": rings, "segs": segs})

def build_mesh():
    me = bpy.data.meshes.new("bench")
    me.vertices.add(N)
    me.vertices.foreach_set("co", coords.astype(np.float32).ravel())
    me.loops.add(4 * F); me.polygons.add(F)
    me.loops.foreach_set("vertex_index", loops_idx)
    me.polygons.foreach_set("loop_start", (np.arange(F, dtype=np.int32) * 4))
    me.polygons.foreach_set("loop_total", np.full(F, 4, dtype=np.int32))
    me.update()
    return me

rss0 = rss_mb()
me, t_build, _ = timed(build_mesh)
obj = bpy.data.objects.new("bench", me)
bpy.context.scene.collection.objects.link(obj)
res["mesh_build_s"] = t_build
res["edges"] = len(me.edges)
res["rss_after_mesh_mb"] = rss_mb(); res["rss_mesh_delta_mb"] = res["rss_after_mesh_mb"] - rss0

# ---- foreach_get 读坐标/法线 ----
def read_coords():
    arr = np.empty(N * 3, dtype=np.float32)
    me.vertices.foreach_get("co", arr)
    return arr.reshape(-1, 3)
co32, t_read, _ = timed(read_coords, 3)
res["foreach_get_co_s"] = t_read
def read_normals():
    arr = np.empty(N * 3, dtype=np.float32)
    me.vertices.foreach_get("normal", arr)
    return arr.reshape(-1, 3)
normals, t_nread, _ = timed(read_normals, 3)
res["foreach_get_normal_s"] = t_nread
co = co32.astype(np.float64)

# ---- 虚拟相机投影: 相机 (0,0,4) 看原点, fov_y=50deg, 1920x1080 ----
W, H = 1920, 1080; CAM = np.array([0.0, 0.0, 4.0])
f = 1.0 / math.tan(math.radians(25.0)); aspect = W / H
def project(p):
    depth = CAM[2] - p[:, 2]
    ndc_x = (f / aspect) * p[:, 0] / depth
    ndc_y = f * p[:, 1] / depth
    return np.stack([(ndc_x * 0.5 + 0.5) * W, (ndc_y * 0.5 + 0.5) * H], axis=1), depth
screen, t_proj, _ = timed(lambda: project(co), 3)
screen, depth = screen
res["project_s"] = t_proj

# ---- 不规则闭合套索: 中心偏移, 半径随角度变化, 48 点 (屏幕像素坐标) ----
t_ang = np.linspace(0, 2 * math.pi, 48, endpoint=False)
rad = 150.0 + 35.0 * np.sin(3 * t_ang + 0.7) + 20.0 * np.cos(5 * t_ang)
lasso = np.stack([W / 2 + 90 + rad * np.cos(t_ang), H / 2 + 60 + rad * np.sin(t_ang)], axis=1)
res["lasso_points"] = 48

def pip_numpy(pts, poly):
    x, y = pts[:, 0], pts[:, 1]
    inside = np.zeros(len(pts), dtype=bool)
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]; x2, y2 = poly[(i + 1) % n]
        cond = ((y1 > y) != (y2 > y)) & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
        inside ^= cond
    return inside

def lasso_numpy():
    mn, mx = lasso.min(axis=0), lasso.max(axis=0)
    cand = np.nonzero((screen[:, 0] >= mn[0]) & (screen[:, 0] <= mx[0]) &
                      (screen[:, 1] >= mn[1]) & (screen[:, 1] <= mx[1]))[0]
    hit = cand[pip_numpy(screen[cand], lasso)]
    return cand, hit
(cand, hit), t_lasso, all_t = timed(lasso_numpy, 3)
res["lasso_numpy_s"] = t_lasso; res["lasso_numpy_all_s"] = all_t
res["bbox_candidates"] = int(len(cand)); res["inside_total"] = int(len(hit))

# 纯 Python 循环 (bbox 候选子集; 候选过大时抽样 100k 并标注外推)
def pip_python(pts_list, poly_list):
    out = []
    n = len(poly_list)
    for idx, (x, y) in pts_list:
        inside = False
        x1, y1 = poly_list[-1]
        for i in range(n):
            x2, y2 = poly_list[i]
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
            x1, y1 = x2, y2
        if inside:
            out.append(idx)
    return out
poly_list = [tuple(p) for p in lasso]
PY_CAP = 100000
cand_py = cand if len(cand) <= PY_CAP else cand[np.linspace(0, len(cand) - 1, PY_CAP).astype(int)]
pts_py = [(int(i), (float(screen[i, 0]), float(screen[i, 1]))) for i in cand_py]
hit_py, t_py, _ = timed(lambda: pip_python(pts_py, poly_list))
res["lasso_python_s_measured"] = t_py
res["lasso_python_measured_on"] = int(len(cand_py))
res["lasso_python_extrapolated_full_candidates_s"] = t_py * len(cand) / max(1, len(cand_py))
res["python_numpy_agree_on_sample"] = bool(
    set(hit_py) == set(cand_py[pip_numpy(screen[cand_py], lasso)].tolist()))

# ---- 背面剔除: 法线朝向相机 ----
view_dir = CAM - co
front = np.einsum("ij,ij->i", normals.astype(np.float64), view_dir) > 0
hit_front = hit[front[hit]]; hit_back = hit[~front[hit]]
res["inside_front"] = int(len(hit_front)); res["inside_back"] = int(len(hit_back))
res["backface_false_rate_without_filter"] = float(len(hit_back) / max(1, len(hit)))

# ---- 区域统计: 中心/边界/平均法线 ----
sel = co[hit_front]
res["region_center"] = sel.mean(axis=0).tolist() if len(sel) else None
res["region_bbox_min"] = sel.min(axis=0).tolist() if len(sel) else None
res["region_bbox_max"] = sel.max(axis=0).tolist() if len(sel) else None
mn_n = normals[hit_front].mean(axis=0); mn_n = mn_n / max(1e-12, np.linalg.norm(mn_n))
res["region_mean_normal"] = mn_n.tolist()

# ---- 面/边圈内判定 (numpy) ----
face_verts = loops_idx.reshape(F, 4)
sel_mask = np.zeros(N, dtype=bool); sel_mask[hit_front] = True
def faces_inside():
    m = sel_mask[face_verts]
    return int(m.all(axis=1).sum()), int(m.any(axis=1).sum())
(f_all, f_any), t_faces, _ = timed(faces_inside, 3)
res["faces_all_inside"] = f_all; res["faces_any_inside"] = f_any; res["faces_classify_s"] = t_faces
def edges_inside():
    ev = np.empty(len(me.edges) * 2, dtype=np.int32)
    me.edges.foreach_get("vertices", ev)
    ev = ev.reshape(-1, 2)
    m = sel_mask[ev]
    return int(m.all(axis=1).sum()), int(m.any(axis=1).sum())
(e_all, e_any), t_edges, _ = timed(edges_inside, 3)
res["edges_all_inside"] = e_all; res["edges_any_inside"] = e_any; res["edges_classify_s"] = t_edges

# ---- 平滑权重: 选中点到套索边界的屏幕距离 -> smoothstep 衰减 ----
def smooth_weights():
    pts = screen[hit_front]
    dmin = np.full(len(pts), 1e18)
    n = len(lasso)
    for i in range(n):
        p1 = lasso[i]; p2 = lasso[(i + 1) % n]; ab = p2 - p1
        tt = np.clip(((pts - p1) @ ab) / (ab @ ab), 0.0, 1.0)
        d = np.linalg.norm(pts - (p1 + np.outer(tt, ab)), axis=1)
        dmin = np.minimum(dmin, d)
    band = 60.0
    u = np.clip(dmin / band, 0.0, 1.0)
    return u * u * (3 - 2 * u)
w, t_smooth, _ = timed(smooth_weights, 3)
res["smooth_weight_s"] = t_smooth
res["smooth_weight_mean"] = float(w.mean()) if len(w) else None

# ---- BVH 构建 + ray_cast 遮挡抽样 ----
dg = bpy.context.evaluated_depsgraph_get()
rss0 = rss_mb()
bvh, t_bvh, _ = timed(lambda: BVHTree.FromObject(obj, dg))
res["bvh_build_s"] = t_bvh; res["rss_bvh_delta_mb"] = rss_mb() - rss0
SAMPLE = min(2000, len(hit_front))
sample_idx = hit_front[np.linspace(0, len(hit_front) - 1, SAMPLE).astype(int)] if SAMPLE else hit_front
def occlusion_sample():
    occluded = 0
    for i in sample_idx:
        p = co[i]; direction = p - CAM; dist = np.linalg.norm(direction)
        loc, nor, fidx, d = bvh.ray_cast(tuple(CAM), tuple(direction / dist), dist - 1e-4)
        if loc is not None and d < dist - 1e-3:
            occluded += 1
    return occluded
occ, t_occ, _ = timed(occlusion_sample)
res["bvh_ray_sample_n"] = int(SAMPLE); res["bvh_ray_sample_s"] = t_occ
res["bvh_ray_per_ray_us"] = t_occ / max(1, SAMPLE) * 1e6
res["bvh_occluded_in_front_sample"] = int(occ)
res["bvh_occluded_rate_front_sample"] = float(occ / max(1, SAMPLE))
res["bvh_extrapolated_all_front_s"] = t_occ / max(1, SAMPLE) * len(hit_front)
# 背面点遮挡验证: 背面选中点应几乎全部被正面遮挡
sample_back = hit_back[np.linspace(0, len(hit_back) - 1, min(500, len(hit_back))).astype(int)] if len(hit_back) else hit_back
def occlusion_back():
    occluded = 0
    for i in sample_back:
        p = co[i]; direction = p - CAM; dist = np.linalg.norm(direction)
        loc, nor, fidx, d = bvh.ray_cast(tuple(CAM), tuple(direction / dist), dist - 1e-4)
        if loc is not None and d < dist - 1e-3:
            occluded += 1
    return occluded
occ_b, t_occ_b, _ = timed(occlusion_back)
res["bvh_back_sample_n"] = int(len(sample_back)); res["bvh_back_occluded"] = int(occ_b)
res["bvh_back_occluded_rate"] = float(occ_b / max(1, len(sample_back)))

# ---- KDTree: 构建(逐点 insert) + 邻域 + 对称查询 ----
rss0 = rss_mb()
def build_kd():
    kd = KDTree(N)
    for i in range(N):
        kd.insert((float(co[i, 0]), float(co[i, 1]), float(co[i, 2])), i)
    kd.balance()
    return kd
kd, t_kd, _ = timed(build_kd)
res["kdtree_build_s"] = t_kd; res["rss_kdtree_delta_mb"] = rss_mb() - rss0
center = tuple(sel.mean(axis=0)) if len(sel) else (0, 0, 1)
rng_res, t_range, _ = timed(lambda: kd.find_range(center, 0.3), 3)
res["kdtree_find_range_0.3_s"] = t_range; res["kdtree_find_range_0.3_n"] = len(rng_res)
nn_res, t_nn, _ = timed(lambda: kd.find_n(center, 100), 3)
res["kdtree_find_n100_s"] = t_nn
# 对称: 选中点镜像 x->-x 后找最近点 (抽样1000)
sym_idx = hit_front[np.linspace(0, len(hit_front) - 1, min(1000, len(hit_front))).astype(int)] if len(hit_front) else hit_front
def symmetry_query():
    dists = []
    for i in sym_idx:
        p = co[i]
        co_f, idx_f, dist_f = kd.find((-p[0], p[1], p[2]))
        dists.append(dist_f)
    return dists
sym_d, t_sym, _ = timed(symmetry_query)
res["symmetry_sample_n"] = int(len(sym_idx)); res["symmetry_query_s"] = t_sym
res["symmetry_mean_nearest_dist"] = float(np.mean(sym_d)) if sym_d else None
res["symmetry_max_nearest_dist"] = float(np.max(sym_d)) if sym_d else None

# ---- 屏幕网格分桶: 视角固定时预建, 每次圈选只查相交桶 ----
CELL = 64
gw, gh = W // CELL + 1, H // CELL + 1
def build_grid():
    cx = np.clip((screen[:, 0] // CELL).astype(int), 0, gw - 1)
    cy = np.clip((screen[:, 1] // CELL).astype(int), 0, gh - 1)
    key = cy * gw + cx
    order = np.argsort(key, kind="stable")
    counts = np.bincount(key, minlength=gw * gh)
    starts = np.concatenate([[0], np.cumsum(counts)])
    return order, starts
(order, starts), t_grid, _ = timed(build_grid)
res["screen_grid_build_s"] = t_grid
def grid_query():
    mn, mx = lasso.min(axis=0), lasso.max(axis=0)
    x0, x1 = max(0, int(mn[0] // CELL)), min(gw - 1, int(mx[0] // CELL))
    y0, y1 = max(0, int(mn[1] // CELL)), min(gh - 1, int(mx[1] // CELL))
    parts = []
    for gy in range(y0, y1 + 1):
        for gx in range(x0, x1 + 1):
            k = gy * gw + gx
            parts.append(order[starts[k]:starts[k + 1]])
    cand_g = np.concatenate(parts) if parts else np.empty(0, dtype=int)
    # 桶内仍需 bbox+pip 精确判定
    m = ((screen[cand_g, 0] >= mn[0]) & (screen[cand_g, 0] <= mx[0]) &
         (screen[cand_g, 1] >= mn[1]) & (screen[cand_g, 1] <= mx[1]))
    cand_g = cand_g[m]
    return cand_g[pip_numpy(screen[cand_g], lasso)], len(cand_g)
(hit_g, cand_g_n), t_grid_q, _ = timed(grid_query, 3)
res["screen_grid_query_s"] = t_grid_q
res["screen_grid_candidates_after_bbox"] = int(cand_g_n)
res["screen_grid_matches_full"] = bool(set(hit_g.tolist()) == set(hit.tolist()))

# 简化套索(每3点取1, 16点)对比: 耗时与结果差异率
lasso16 = lasso[::3]
def lasso16_fn():
    mn, mx = lasso16.min(axis=0), lasso16.max(axis=0)
    cand16 = np.nonzero((screen[:,0]>=mn[0])&(screen[:,0]<=mx[0])&(screen[:,1]>=mn[1])&(screen[:,1]<=mx[1]))[0]
    return cand16[pip_numpy(screen[cand16], lasso16)]
hit16, t16, _ = timed(lasso16_fn, 3)
res["lasso16_numpy_s"] = t16; res["lasso16_inside"] = int(len(hit16))
res["lasso16_symdiff_rate_vs_48"] = float(len(set(hit16.tolist()) ^ set(hit.tolist())) / max(1, len(hit)))
res["loadavg_at_end"] = list(os.getloadavg())
res["rss_end_mb"] = rss_mb()
res["rss_total_delta_mb"] = res["rss_end_mb"] - res["rss_start_mb"]
with open(OUT, "w") as fh:
    json.dump(res, fh, indent=2, ensure_ascii=False)
print("BENCH_DONE", TARGET, "verts", N, "inside_front", len(hit_front),
      "lasso_numpy_ms", round(t_lasso * 1000, 2), "bvh_build_s", round(t_bvh, 3),
      "kd_build_s", round(t_kd, 3), "rss_delta_mb", round(res["rss_total_delta_mb"], 1))
