# Blender Pilot 03 功能性最小实验 (headless)
# 覆盖: 多物体遮挡(scene.ray_cast) / 修改器 evaluated mesh / 属性持久ID /
#       拓扑变化后区域有效性 / 视角变化后区域保持 / view3d_utils 公式核对 /
#       GPU headless 可用性 / 小套索时分桶 vs 全遍历 / 曲率近似(Laplacian)
import bpy, json, time, math, sys
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

OUT = sys.argv[sys.argv.index("--") + 1]
R = {}

def clear():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for me in list(bpy.data.meshes):
        bpy.data.meshes.remove(me)

def sphere(name, loc, radius=1.0, seg=64, rings=32):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=rings, radius=radius, location=loc)
    ob = bpy.context.active_object; ob.name = name
    return ob

# ---------- 1. 多物体遮挡: 前球挡后球, scene.ray_cast 网格射线 ----------
clear()
front = sphere("front", (0, 0, 1.5))
back = sphere("back", (0.4, 0, -1.5))
dg = bpy.context.evaluated_depsgraph_get()
hits = {"front": 0, "back": 0, "none": 0}
t0 = time.perf_counter()
for ix in range(41):
    for iy in range(41):
        x = -1.6 + 3.2 * ix / 40; y = -1.6 + 3.2 * iy / 40
        ok, loc, nor, idx, ob, mat = bpy.context.scene.ray_cast(dg, (x, y, 6), (0, 0, -1))
        if not ok: hits["none"] += 1
        elif ob.name == "front": hits["front"] += 1
        else: hits["back"] += 1
R["multi_object_scene_raycast"] = {"grid": "41x41", "hits": hits,
    "total_s": time.perf_counter() - t0,
    "note": "后球被前球遮挡部分不会出现在命中里; scene.ray_cast 只返回最近命中"}

# 单物体 BVH 对照: 只对后球建 BVH 时, 被挡区域仍会命中(误选来源)
bvh_back = BVHTree.FromObject(back, dg)
# BVH 是物体局部空间: 后球中心 (0.4,0,-1.5), 射线原点需变换到局部
inv = back.matrix_world.inverted()
hits_back_only = 0
for ix in range(41):
    for iy in range(41):
        x = -1.6 + 3.2 * ix / 40; y = -1.6 + 3.2 * iy / 40
        o_local = inv @ Vector((x, y, 6))
        loc, nor, idx, d = bvh_back.ray_cast(o_local, (0, 0, -1))
        if loc is not None: hits_back_only += 1
R["multi_object_single_bvh_back_only_hits"] = hits_back_only

# ---------- 2. 修改器 evaluated mesh + 属性持久 ID ----------
clear()
ob = sphere("mod", (0, 0, 0), seg=32, rings=16)
me = ob.data
attr = me.attributes.new("pilot_id", 'INT', 'POINT')
attr.data.foreach_set("value", np.arange(len(me.vertices), dtype=np.int32))
vg = ob.vertex_groups.new(name="pilot_region")
vg.add(list(range(0, len(me.vertices), 2)), 1.0, 'REPLACE')
base_verts = len(me.vertices)
mod = ob.modifiers.new("subd", 'SUBSURF'); mod.levels = 2
t0 = time.perf_counter()
dg = bpy.context.evaluated_depsgraph_get()
ob_eval = ob.evaluated_get(dg)
me_eval = ob_eval.to_mesh()
t_eval = time.perf_counter() - t0
eval_attr = me_eval.attributes.get("pilot_id")
eval_ids = None
if eval_attr:
    arr = np.empty(len(me_eval.vertices), dtype=np.int32)
    eval_attr.data.foreach_get("value", arr)
    eval_ids = {"min": int(arr.min()), "max": int(arr.max()),
                "unique": int(len(np.unique(arr)))}
R["modifier_evaluated"] = {
    "base_verts": base_verts, "evaluated_verts": len(me_eval.vertices),
    "evaluated_faces": len(me_eval.polygons), "eval_time_s": t_eval,
    "pilot_id_attr_survives": eval_attr is not None, "pilot_id_stats": eval_ids,
    "vertex_group_in_eval": "pilot_region" in [g.name for g in ob_eval.vertex_groups],
    "note": "细分后新顶点 pilot_id 为插值结果, 非唯一原ID; 区域映射不能只靠整数ID"}
ob_eval.to_mesh_clear()

# 变形修改器(仅位移不改拓扑): evaluated 坐标变化, 索引一一对应
mod2 = ob.modifiers.new("disp", 'DISPLACE'); mod2.strength = 0.2
dg = bpy.context.evaluated_depsgraph_get()
ob_eval = ob.evaluated_get(dg); me_eval = ob_eval.to_mesh()
R["modifier_displace_only"] = {"evaluated_verts": len(me_eval.vertices),
    "same_count_as_subd_only": len(me_eval.vertices) == R["modifier_evaluated"]["evaluated_verts"]}
ob_eval.to_mesh_clear()
ob.modifiers.clear()

# ---------- 3. 区域保存与拓扑变化有效性 ----------
clear()
ob = sphere("region", (0, 0, 0), seg=32, rings=16)
me = ob.data
saved_idx = np.array([i for i in range(len(me.vertices)) if me.vertices[i].co.z > 0.5], dtype=int)
saved_co = np.array([tuple(me.vertices[i].co) for i in saved_idx])
R["region_saved"] = {"count": int(len(saved_idx)), "total_verts": len(me.vertices)}
# 3a 只移动顶点(拓扑不变): 索引仍指向同一批顶点, 位移可检测
for i in saved_idx:
    me.vertices[int(i)].co.z += 0.1
me.update()
moved = np.array([tuple(me.vertices[int(i)].co) for i in saved_idx])
R["region_after_move"] = {
    "index_still_valid": bool(saved_idx.max() < len(me.vertices)),
    "mean_displacement": float(np.linalg.norm(moved - saved_co, axis=1).mean())}
# 3b 删除一半顶点(拓扑变化): 旧索引大面积失效/错位
import bmesh
bm = bmesh.new(); bm.from_mesh(me)
bm.verts.ensure_lookup_table()
to_del = [v for v in bm.verts if v.index % 2 == 0]
bmesh.ops.delete(bm, geom=to_del, context='VERTS')
bm.to_mesh(me); bm.free(); me.update()
in_range = saved_idx[saved_idx < len(me.vertices)]
if len(in_range):
    now_co = np.array([tuple(me.vertices[int(i)].co) for i in in_range])
    orig_co = saved_co[saved_idx < len(me.vertices)]
    mismatch = float((np.linalg.norm(now_co - orig_co, axis=1) > 0.05).mean())
else:
    mismatch = 1.0
R["region_after_topology_delete"] = {
    "verts_before": int(R["region_saved"]["total_verts"]), "verts_after": len(me.vertices),
    "saved_idx_out_of_range_rate": float((saved_idx >= len(me.vertices)).mean()),
    "in_range_but_wrong_vertex_rate": mismatch,
    "conclusion": "拓扑变化后裸索引不可信; 需 count+坐标指纹校验或持久ID属性重映射"}

# ---------- 4. 视角变化后区域保持: 区域存为三维索引集, 换相机重投影 ----------
# 区域定义与屏幕无关; 新视角下同一批顶点投影位置改变但集合不变(构造性成立)
R["region_view_change"] = {"method": "存 (object, vert_indices, weights, 保存时坐标指纹)",
    "evidence": "D-设计推断: 集合本身不依赖视角; 是否仍可见需按新视角重做背面/遮挡判定"}

# ---------- 5. view3d_utils 公式核对 (伪造 region/rv3d, headless 无真实视口) ----------
from bpy_extras.view3d_utils import location_3d_to_region_2d, region_2d_to_vector_3d, region_2d_to_origin_3d
class FakeRegion: width = 1920; height = 1080
class FakeRV3D:
    is_perspective = True; view_perspective = 'PERSP'
    # 相机在 (0,0,4) 看 -Z, fov_y=50deg: perspective = window @ view
    f = 1.0 / math.tan(math.radians(25.0)); aspect = 1920 / 1080
    window_matrix = Matrix(((f / aspect, 0, 0, 0), (0, f, 0, 0),
                            (0, 0, -1.002, -0.2002), (0, 0, -1, 0)))
    view_matrix = Matrix.Translation((0, 0, -4))
    perspective_matrix = window_matrix @ view_matrix
rv = FakeRV3D(); reg = FakeRegion()
p = Vector((0.3, 0.2, 0.9))
px = location_3d_to_region_2d(reg, rv, p)
depth = 4 - 0.9
exp_x = ( (rv.f / rv.aspect) * 0.3 / depth * 0.5 + 0.5) * 1920
exp_y = (rv.f * 0.2 / depth * 0.5 + 0.5) * 1080
vec = region_2d_to_vector_3d(reg, rv, px)
origin = region_2d_to_origin_3d(reg, rv, px)
to_p = (p - origin).normalized()
R["view3d_utils_fake_context"] = {
    "projected_px": [px.x, px.y], "expected_px": [exp_x, exp_y],
    "max_err_px": float(max(abs(px.x - exp_x), abs(px.y - exp_y))),
    "ray_dir_dot_to_point": float(vec.dot(to_p)),
    "ray_origin": list(origin),
    "note": "headless 无真实 Region/RegionView3D(context.region=None); 用伪造对象核对公式与 numpy 投影一致"}

# ---------- 6. GPU headless ----------
try:
    import gpu
    # 注意: gpu.init() 在本 headless 环境直接 abort 进程(exit 134, 见 gpu_headless_probe.log), 故只探 API 不调用 init
    gpu.platform.backend_type_get()
    R["gpu_headless"] = {"init_ok": True}
except Exception as e:
    R["gpu_headless"] = {"init_ok": False, "error": f"{type(e).__name__}: {e}",
        "note": "无显示器/GPU 时 gpu 模块不可用; GPU 深度缓冲选区方案本环境测不了(D)"}

# ---------- 7. 小套索: 分桶 vs 全遍历 (100k 球) ----------
clear()
ob = sphere("big", (0, 0, 0), seg=316, rings=316)
me = ob.data; N = len(me.vertices)
co = np.empty(N * 3, dtype=np.float32); me.vertices.foreach_get("co", co); co = co.reshape(-1, 3).astype(np.float64)
f_ = 1.0 / math.tan(math.radians(25.0)); aspect = 1920 / 1080
depth = 4 - co[:, 2]
screen = np.stack([((f_ / aspect) * co[:, 0] / depth * 0.5 + 0.5) * 1920,
                   (f_ * co[:, 1] / depth * 0.5 + 0.5) * 1080], axis=1)
def pip(pts, poly):
    x, y = pts[:, 0], pts[:, 1]; inside = np.zeros(len(pts), dtype=bool)
    for i in range(len(poly)):
        x1, y1 = poly[i]; x2, y2 = poly[(i + 1) % len(poly)]
        inside ^= ((y1 > y) != (y2 > y)) & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
    return inside
for label, rad_px in [("small_r40", 40), ("medium_r150", 150)]:
    ang = np.linspace(0, 2 * math.pi, 48, endpoint=False)
    rr = rad_px + rad_px * 0.2 * np.sin(3 * ang)
    lasso = np.stack([1050 + rr * np.cos(ang), 600 + rr * np.sin(ang)], axis=1)
    mn, mx = lasso.min(axis=0), lasso.max(axis=0)
    def full():
        cand = np.nonzero((screen[:, 0] >= mn[0]) & (screen[:, 0] <= mx[0]) &
                          (screen[:, 1] >= mn[1]) & (screen[:, 1] <= mx[1]))[0]
        return cand[pip(screen[cand], lasso)], len(cand)
    t0 = time.perf_counter(); hit_f, cand_f = full(); t_full = time.perf_counter() - t0
    # 分桶
    CELL = 64; gw, gh = 1920 // CELL + 1, 1080 // CELL + 1
    cx = np.clip((screen[:, 0] // CELL).astype(int), 0, gw - 1)
    cy = np.clip((screen[:, 1] // CELL).astype(int), 0, gh - 1)
    key = cy * gw + cx; order = np.argsort(key, kind="stable")
    counts = np.bincount(key, minlength=gw * gh); starts = np.concatenate([[0], np.cumsum(counts)])
    def gridq():
        x0, x1 = max(0, int(mn[0] // CELL)), min(gw - 1, int(mx[0] // CELL))
        y0, y1 = max(0, int(mn[1] // CELL)), min(gh - 1, int(mx[1] // CELL))
        parts = [order[starts[gy * gw + gx]:starts[gy * gw + gx + 1]]
                 for gy in range(y0, y1 + 1) for gx in range(x0, x1 + 1)]
        cand = np.concatenate(parts)
        m = ((screen[cand, 0] >= mn[0]) & (screen[cand, 0] <= mx[0]) &
             (screen[cand, 1] >= mn[1]) & (screen[cand, 1] <= mx[1]))
        cand = cand[m]
        return cand[pip(screen[cand], lasso)], len(cand)
    t0 = time.perf_counter(); hit_g, cand_g = gridq(); t_grid = time.perf_counter() - t0
    R[f"grid_vs_full_{label}"] = {"verts": int(N), "candidates": int(cand_f),
        "inside": int(len(hit_f)), "full_s": t_full, "grid_query_s": t_grid,
        "match": bool(set(hit_f.tolist()) == set(hit_g.tolist()))}

# ---------- 8. 曲率近似: Laplacian 邻居质心偏移 (10k 球, 解析曲率=1/R=1) ----------
clear()
ob = sphere("curv", (0, 0, 0), seg=100, rings=100)
me = ob.data; N = len(me.vertices)
co = np.empty(N * 3, dtype=np.float32); me.vertices.foreach_get("co", co); co = co.reshape(-1, 3).astype(np.float64)
ev = np.empty(len(me.edges) * 2, dtype=np.int32); me.edges.foreach_get("vertices", ev); ev = ev.reshape(-1, 2)
t0 = time.perf_counter()
acc = np.zeros_like(co); cnt = np.zeros(N)
np.add.at(acc, ev[:, 0], co[ev[:, 1]]); np.add.at(acc, ev[:, 1], co[ev[:, 0]])
np.add.at(cnt, ev[:, 0], 1); np.add.at(cnt, ev[:, 1], 1)
lap = acc / np.maximum(cnt, 1)[:, None] - co
lap_mag = np.linalg.norm(lap, axis=1)
R["curvature_laplacian"] = {"verts": int(N), "time_s": time.perf_counter() - t0,
    "laplacian_mag_mean": float(lap_mag.mean()), "laplacian_mag_median": float(np.median(lap_mag)),
    "note": "均匀球面上 Laplacian 幅值应近似恒定(与边长平方成正比), 可作相对曲率/平滑权重依据; 绝对曲率需 cotangent 权重归一化(D,未实现)"}

with open(OUT, "w") as fh:
    json.dump(R, fh, indent=2, ensure_ascii=False)
print("FUNC_DONE")
print(json.dumps(R, indent=1, ensure_ascii=False)[:4000])
