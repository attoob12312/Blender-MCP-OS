"""04b: apply 成本拆解 + 干净 undo 语义。blender -b --python benchmark_04b_breakdown.py -- out.json"""
import json, os, statistics, sys, time
import bpy, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from example_04_queue_incremental import IncrementalRegionEdit
OUT = sys.argv[sys.argv.index("--") + 1]
R = {}

def med(fn, reps=7):
    ts = []
    for _ in range(reps):
        t0 = time.perf_counter(); fn(); ts.append(1000 * (time.perf_counter() - t0))
    return {"median_ms": round(statistics.median(ts), 3), "min_ms": round(min(ts), 3)}

def grid(subdiv):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=subdiv, y_subdivisions=subdiv, size=2.0)
    return bpy.context.active_object

for subdiv in (315, 999):
    obj = grid(subdiv); mesh = obj.data; n = len(mesh.vertices)
    buf = np.empty(n * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", buf)
    coords = buf.reshape(-1, 3)
    r = np.hypot(coords[:, 0], coords[:, 1]); mask = r < 0.3
    idx = np.nonzero(mask)[0]; w = np.clip(1 - r[mask] / 0.3, 0, 1) ** 2
    edit = IncrementalRegionEdit(obj, idx, w)
    d = {"verts": n, "affected": int(mask.sum())}
    d["foreach_get_full"] = med(lambda: mesh.vertices.foreach_get("co", buf))
    def numpy_modify():
        c = buf.reshape(-1, 3)
        c[idx] = edit.base + w[:, None] * 0.15 * edit.direction
    d["numpy_modify_affected_only"] = med(numpy_modify)
    d["foreach_set_full"] = med(lambda: mesh.vertices.foreach_set("co", buf))
    d["mesh_update"] = med(lambda: mesh.update())
    try:
        d["mesh_update_tag_DATA"] = med(lambda: obj.update_tag(refresh={"DATA"}))
    except Exception as e:
        d["mesh_update_tag_DATA_error"] = repr(e)
    d["obj_update_tag_DATA"] = med(lambda: obj.update_tag(refresh={"DATA"}))
    d["mesh_update_tag_empty"] = med(lambda: mesh.update_tag())
    d["view_layer_update_after_tag"] = med(lambda: bpy.context.view_layer.update())
    # 不调 mesh.update，只 foreach_set + update_tag，depsgraph 能否看到新 z
    edit.apply(0.0)
    numpy_modify(); mesh.vertices.foreach_set("co", buf)
    obj.update_tag(refresh={"DATA"})
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(dg)
    eb = np.empty(n * 3, dtype=np.float32)
    eo.data.vertices.foreach_get("co", eb)
    d["eval_zmax_without_mesh_update"] = float(eb.reshape(-1, 3)[:, 2].max())
    # 逐顶点循环（不调 mesh.update）
    edit.apply(0.0)
    def loop_write():
        verts = mesh.vertices
        for i, b, wi in zip(idx.tolist(), edit.base.tolist(), w.tolist()):
            verts[i].co = (b[0], b[1], b[2] + wi * 0.15)
    d["per_vertex_loop_no_update"] = med(loop_write, reps=5)
    obj.update_tag(refresh={"DATA"}); bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get(); eo = obj.evaluated_get(dg)
    eo.data.vertices.foreach_get("co", eb)
    d["eval_zmax_after_loop_write"] = float(eb.reshape(-1, 3)[:, 2].max())
    # 属性 API 写 position（同样全量）
    attr = mesh.attributes["position"]
    d["attribute_foreach_set_full"] = med(lambda: attr.data.foreach_set("vector", buf))
    R[f"breakdown_{n}"] = d

# 干净 undo：每阶段只 push 一次，记录 z_max 轨迹
obj = grid(315); mesh = obj.data; n = len(mesh.vertices)
buf = np.empty(n * 3, dtype=np.float32)
mesh.vertices.foreach_get("co", buf)
coords = buf.reshape(-1, 3)
r = np.hypot(coords[:, 0], coords[:, 1]); mask = r < 0.3
edit = IncrementalRegionEdit(obj, np.nonzero(mask)[0], np.clip(1 - r[mask] / 0.3, 0, 1) ** 2)
name = obj.name
def zmax():
    o = bpy.data.objects[name]; b = np.empty(len(o.data.vertices) * 3, dtype=np.float32)
    o.data.vertices.foreach_get("co", b); return round(float(b.reshape(-1, 3)[:, 2].max()), 4)
traj = {"initial_zmax": zmax()}
t0 = time.perf_counter(); bpy.ops.ed.undo_push(message="base")
traj["push_base_ms"] = round(1000 * (time.perf_counter() - t0), 2)
edit.add_increment(0.1); edit.add_increment(0.1); edit.halve_last_increment()
traj["after_3_edits_zmax"] = zmax()   # 期望 0.15
t0 = time.perf_counter(); bpy.ops.ed.undo_push(message="raised")
traj["push_raised_ms"] = round(1000 * (time.perf_counter() - t0), 2)
def tryop(fn):
    try: return [str(fn()), zmax()]
    except Exception as e: return ["ERROR:"+repr(e), zmax()]
traj["undo_1"] = tryop(bpy.ops.ed.undo)
traj["redo_1"] = tryop(bpy.ops.ed.redo)
traj["undo_2"] = tryop(bpy.ops.ed.undo)
traj["undo_3"] = tryop(bpy.ops.ed.undo)
R["undo_clean_100k"] = traj

# 合并撤销验证：只在整段连续操作前 push 一次，undo 一次应回到最初
obj = grid(99); mesh = obj.data; n = len(mesh.vertices)
buf = np.empty(n * 3, dtype=np.float32); mesh.vertices.foreach_get("co", buf)
coords = buf.reshape(-1, 3); r = np.hypot(coords[:, 0], coords[:, 1]); mask = r < 0.3
edit = IncrementalRegionEdit(obj, np.nonzero(mask)[0], np.clip(1 - r[mask] / 0.3, 0, 1) ** 2)
name = obj.name
bpy.ops.ed.undo_push(message="session start")
edit.add_increment(0.1); edit.add_increment(0.1); edit.halve_last_increment()
z_before = zmax()
bpy.ops.ed.undo_push(message="session end")  # 提交点
try: res = str(bpy.ops.ed.undo())
except Exception as e: res = "ERROR:"+repr(e)
R["undo_merged_session"] = {"z_before_undo": z_before, "undo_result": res, "z_after_one_undo": zmax()}

json.dump(R, open(OUT, "w"), ensure_ascii=False, indent=1)
print("[04b]", json.dumps(R, ensure_ascii=False))
