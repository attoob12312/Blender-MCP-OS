"""04 模块 headless 实测。用法:
blender --background --factory-startup --python benchmark_04.py -- out.json
"""
import gc
import json
import os
import resource
import statistics
import sys
import threading
import time

import bpy
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from example_04_queue_incremental import CommandQueue, IncrementalRegionEdit

OUT = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else "/tmp/04_bench.json"
R = {"blender": bpy.app.version_string, "python": sys.version.split()[0],
     "background": bpy.app.background, "tests": {}}


def rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0  # Linux: KB->MB


def ms(fn, reps=5):
    ts = []
    for _ in range(reps):
        t0 = time.perf_counter(); fn(); ts.append(1000 * (time.perf_counter() - t0))
    return {"median_ms": round(statistics.median(ts), 3),
            "min_ms": round(min(ts), 3), "max_ms": round(max(ts), 3), "reps": reps}


def make_grid(subdiv):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    t0 = time.perf_counter()
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=subdiv, y_subdivisions=subdiv, size=2.0)
    obj = bpy.context.active_object
    return obj, 1000 * (time.perf_counter() - t0)


# ---------------------------------------------------------- 1 连续操作场景
def continuous(subdiv, radius):
    obj, create_ms = make_grid(subdiv)
    n = len(obj.data.vertices)
    buf = np.empty(n * 3, dtype=np.float32)
    obj.data.vertices.foreach_get("co", buf)
    coords = buf.reshape(-1, 3)
    r = np.hypot(coords[:, 0], coords[:, 1])
    mask = r < radius
    weights = np.clip(1.0 - r[mask] / radius, 0, 1) ** 2
    t0 = time.perf_counter()
    edit = IncrementalRegionEdit(obj, np.nonzero(mask)[0], weights)
    capture_ms = 1000 * (time.perf_counter() - t0)

    steps = {}
    for label, fn in [("raise_0.1", lambda: edit.add_increment(0.1)),
                      ("raise_again_0.1", lambda: edit.add_increment(0.1)),
                      ("halve_last", edit.halve_last_increment),
                      ("restore", edit.restore)]:
        t0 = time.perf_counter(); amp = fn()
        steps[label] = {"amplitude": amp, "ms": round(1000 * (time.perf_counter() - t0), 3)}
    # 正确性：恢复后与原始坐标逐点比
    obj.data.vertices.foreach_get("co", buf)
    err = float(np.abs(buf.reshape(-1, 3)[edit.indices] - edit.base).max())
    # 重复 apply 中位数（参数预览的单步成本，不含 depsgraph）
    apply_med = ms(lambda: edit.apply(0.15), reps=9)
    edit.restore()
    # depsgraph：标脏后 view_layer.update / evaluated 访问
    edit.apply(0.15)
    dg_first = ms(lambda: bpy.context.view_layer.update(), reps=1)
    edit.apply(0.16)
    dg_after_tag = ms(lambda: bpy.context.view_layer.update(), reps=5)
    dg_clean = ms(lambda: bpy.context.view_layer.update(), reps=5)  # 无变更重复刷

    def eval_mesh():
        dg = bpy.context.evaluated_depsgraph_get()
        eo = obj.evaluated_get(dg)
        return len(eo.data.vertices)
    eval_med = ms(eval_mesh, reps=5)
    # 逐顶点 Python 循环写（只写受影响点）vs foreach 全量写
    idx, base, w = edit.indices, edit.base, edit.weights

    def loop_write():
        verts = obj.data.vertices
        for i, b, wi in zip(idx.tolist(), base.tolist(), w.tolist()):
            verts[i].co = (b[0], b[1], b[2] + wi * 0.15)
    loop_ms = ms(loop_write, reps=3)
    edit.restore()
    return {"verts": n, "faces": len(obj.data.polygons), "affected": int(mask.sum()),
            "affected_pct": round(100 * float(mask.mean()), 2),
            "create_grid_ms": round(create_ms, 1), "capture_snapshot_ms": round(capture_ms, 3),
            "snapshot_bytes": edit.snapshot_bytes, "full_coords_bytes": n * 12,
            "snapshot_vs_full_pct": round(100 * edit.snapshot_bytes / (n * 12), 2),
            "steps": steps, "restore_max_err": err, "apply_foreach": apply_med,
            "depsgraph_update_first": dg_first, "depsgraph_update_after_tag": dg_after_tag,
            "depsgraph_update_clean_repeat": dg_clean, "evaluated_get": eval_med,
            "per_vertex_loop_write": loop_ms, "rss_mb_peak_so_far": round(rss_mb(), 1)}


R["tests"]["continuous_fraction_region_r0.3"] = {
    f"{s}x{s}": continuous(s - 1, 0.3) for s in (100, 316, 707, 1000)}
# 固定受影响数 ~小区域，看 apply 成本随总网格规模的变化
R["tests"]["continuous_fixed_small_region"] = {
    f"{s}x{s}": continuous(s - 1, 0.02) for s in (100, 1000)}

# ---------------------------------------------------------- 2 timers / modal headless
fired = []
def _timer_cb():
    fired.append(time.perf_counter())
    return None
bpy.app.timers.register(_timer_cb, first_interval=0.01)
is_reg = bpy.app.timers.is_registered(_timer_cb)
time.sleep(0.3)
R["tests"]["timers_headless"] = {
    "is_registered_after_register": bool(is_reg),
    "fired_during_0.3s_sleep_in_script": len(fired),
    "note": "background 模式无窗口事件循环驱动 timers；GUI 行为本环境测不了"}
if bpy.app.timers.is_registered(_timer_cb):
    bpy.app.timers.unregister(_timer_cb)

class _ModalProbe(bpy.types.Operator):
    bl_idname = "pilot04.modal_probe"
    bl_label = "Modal Probe"
    def invoke(self, context, event):
        return {"RUNNING_MODAL"}
    def modal(self, context, event):
        return {"FINISHED"}
bpy.utils.register_class(_ModalProbe)
modal_res = {}
try:
    modal_res["invoke_result"] = str(bpy.ops.pilot04.modal_probe("INVOKE_DEFAULT"))
except Exception as e:
    modal_res["invoke_error"] = repr(e)
modal_res["context_window_is_none"] = bpy.context.window is None
modal_res["context_area_is_none"] = bpy.context.area is None
bpy.utils.unregister_class(_ModalProbe)
R["tests"]["modal_headless"] = modal_res

# ---------------------------------------------------------- 3 队列：合并/打断/异常/空转成本
q = CommandQueue()
executed = []
def worker():
    for i in range(10000):
        q.submit(lambda i=i: executed.append(i), coalesce_key="param")
t = threading.Thread(target=worker); t0 = time.perf_counter()
t.start(); t.join()
submit_ms = 1000 * (time.perf_counter() - t0)
t0 = time.perf_counter(); q.drain(budget_ms=10000); drain_ms = 1000 * (time.perf_counter() - t0)
R["tests"]["queue_coalesce_10000"] = {
    "submit_from_worker_thread_ms": round(submit_ms, 2), "drain_ms": round(drain_ms, 3),
    "executed": executed, "stats": q.stats}

q2 = CommandQueue()
ran = []
for i in range(50):
    q2.submit(lambda i=i: ran.append(i))
q2.submit(lambda: ran.append("new"), interrupt=True)  # 新指令打断：旧 50 条作废
q2.drain(budget_ms=10000)
R["tests"]["queue_interrupt"] = {"ran": ran, "stats": q2.stats}

q3 = CommandQueue()
order = []
q3.submit(lambda: order.append(1))
q3.submit(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
q3.submit(lambda: order.append(3))
q3.drain(budget_ms=10000)
R["tests"]["queue_exception_isolation"] = {"order": order, "stats": q3.stats}

empty_q = CommandQueue()
t0 = time.perf_counter()
for _ in range(100000):
    empty_q.drain(budget_ms=8.0)
R["tests"]["queue_empty_drain"] = {
    "per_call_us": round(1e6 * (time.perf_counter() - t0) / 100000, 2),
    "note": "空闲轮询单次成本；乘以轮询频率即空闲 CPU 增量估算（推断 D）"}

# 预算分片：100 个各 1ms 的任务，8ms 预算一 tick 能跑几个
q4 = CommandQueue()
for _ in range(100):
    q4.submit(lambda: time.sleep(0.001))
t0 = time.perf_counter(); done, more = q4.drain(budget_ms=8.0)
R["tests"]["queue_budget_slice"] = {"done_in_one_tick": done, "has_more": more,
                                    "tick_ms": round(1000 * (time.perf_counter() - t0), 2)}

# ---------------------------------------------------------- 4 undo 栈（background）
undo_res = {}
obj, _ = make_grid(315)  # ~100k
n = len(obj.data.vertices)
buf = np.empty(n * 3, dtype=np.float32)
obj.data.vertices.foreach_get("co", buf)
coords = buf.reshape(-1, 3)
r = np.hypot(coords[:, 0], coords[:, 1]); mask = r < 0.3
edit = IncrementalRegionEdit(obj, np.nonzero(mask)[0],
                             np.clip(1 - r[mask] / 0.3, 0, 1) ** 2)
try:
    undo_res["undo_before_any_push"] = str(bpy.ops.ed.undo())
except Exception as e:
    undo_res["undo_before_any_push_error"] = repr(e)
undo_res["push_initial"] = ms(lambda: bpy.ops.ed.undo_push(message="pilot04 base"), reps=3)
edit.add_increment(0.1); edit.add_increment(0.1); edit.halve_last_increment()
undo_res["amplitude_before_undo"] = edit.amplitude
undo_res["push_after_edits"] = ms(lambda: bpy.ops.ed.undo_push(message="pilot04 raised"), reps=1)
# undo 回到 base 推送点？连 undo 两次观察
for i in range(2):
    try:
        res = bpy.ops.ed.undo()
        # undo 后旧引用可能失效，按名字重取
        o2 = bpy.data.objects.get(obj.name)
        zmax = None
        if o2:
            b2 = np.empty(len(o2.data.vertices) * 3, dtype=np.float32)
            o2.data.vertices.foreach_get("co", b2)
            zmax = float(b2.reshape(-1, 3)[:, 2].max())
        undo_res[f"undo_{i+1}"] = {"result": str(res), "z_max_after": zmax}
    except Exception as e:
        undo_res[f"undo_{i+1}_error"] = repr(e)
try:
    undo_res["redo"] = str(bpy.ops.ed.redo())
    o2 = bpy.data.objects.get(obj.name)
    b2 = np.empty(len(o2.data.vertices) * 3, dtype=np.float32)
    o2.data.vertices.foreach_get("co", b2)
    undo_res["z_max_after_redo"] = float(b2.reshape(-1, 3)[:, 2].max())
except Exception as e:
    undo_res["redo_error"] = repr(e)
undo_res["verts"] = n
R["tests"]["undo_background_100k"] = undo_res

# 自定义 Operator 带 UNDO 选项经 bpy.ops 调用是否自动入栈（background）
class _UndoOp(bpy.types.Operator):
    bl_idname = "pilot04.undo_op"
    bl_label = "Undo Op"
    bl_options = {"REGISTER", "UNDO"}
    def execute(self, context):
        context.active_object.location.z += 1.0
        return {"FINISHED"}
bpy.utils.register_class(_UndoOp)
op_res = {}
try:
    o = bpy.data.objects.get(obj.name)
    z0 = o.location.z
    op_res["call"] = str(bpy.ops.pilot04.undo_op())
    op_res["z_after_call"] = bpy.data.objects[obj.name].location.z
    op_res["undo"] = str(bpy.ops.ed.undo())
    op_res["z_after_undo"] = bpy.data.objects[obj.name].location.z
    op_res["z_before"] = z0
except Exception as e:
    op_res["error"] = repr(e)
bpy.utils.unregister_class(_UndoOp)
R["tests"]["operator_undo_option_background"] = op_res

# ---------------------------------------------------------- 5 handlers / depsgraph 通知
counts = {"pre": 0, "post": 0}
def _pre(scene, dg=None): counts["pre"] += 1
def _post(scene, dg=None): counts["post"] += 1
bpy.app.handlers.depsgraph_update_pre.append(_pre)
bpy.app.handlers.depsgraph_update_post.append(_post)
bpy.context.view_layer.update()
after_clean = dict(counts)
o = bpy.data.objects[obj.name]
o.location.z += 0.1
bpy.context.view_layer.update()
R["tests"]["handlers"] = {"after_clean_update": after_clean, "after_tagged_update": dict(counts)}
bpy.app.handlers.depsgraph_update_pre.remove(_pre)
bpy.app.handlers.depsgraph_update_post.remove(_post)

# ---------------------------------------------------------- 6 修改器参数预览 vs 直接改网格
obj, _ = make_grid(315)
n = len(obj.data.vertices)
vg = obj.vertex_groups.new(name="pilot_region")
buf = np.empty(n * 3, dtype=np.float32)
obj.data.vertices.foreach_get("co", buf)
coords = buf.reshape(-1, 3)
r = np.hypot(coords[:, 0], coords[:, 1]); mask = r < 0.3
idx = np.nonzero(mask)[0]
# 逐个 add 权重（无批量 API 的成本也记录）
t0 = time.perf_counter()
for i in idx.tolist():
    vg.add([i], float(max(0.0, 1 - r[i] / 0.3) ** 2), "REPLACE")
vg_add_ms = 1000 * (time.perf_counter() - t0)
mod = obj.modifiers.new("pilot_displace", "DISPLACE")
mod.vertex_group = vg.name
mod.strength = 0.0
bpy.context.view_layer.update()

def set_strength_and_eval():
    mod.strength = 0.15
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    return len(obj.evaluated_get(dg).data.vertices)
R["tests"]["displace_modifier_preview_100k"] = {
    "verts": n, "affected": int(mask.sum()), "vertex_group_add_loop_ms": round(vg_add_ms, 1),
    "set_strength_plus_eval": ms(set_strength_and_eval, reps=5),
    "note": "非破坏预览：原网格不动，改 strength 即参数重放；代价是每次 depsgraph 求值"}

# ---------------------------------------------------------- 7 代码重载 / 缓存 / GC / 孤儿清理
src = "def f(x):\n    return x * 2 + 1\n" * 200
R["tests"]["code_recompile_vs_cached"] = {
    "compile_each_time": ms(lambda: compile(src, "<cmd>", "exec"), reps=20),
    "exec_cached_code_object": ms(lambda: exec(compile(src, "<cmd>", "exec"), {}), reps=1),
}
code_obj = compile(src, "<cmd>", "exec")
R["tests"]["code_recompile_vs_cached"]["exec_precompiled"] = ms(
    lambda: exec(code_obj, {}), reps=20)

gc.collect()
before_meshes = len(bpy.data.meshes)
for i in range(200):
    bpy.data.meshes.new(f"orphan_{i}")
t0 = time.perf_counter()
purged = bpy.data.orphans_purge()
R["tests"]["orphans_purge"] = {"meshes_before": before_meshes, "created": 200,
                               "purge_result": str(purged),
                               "ms": round(1000 * (time.perf_counter() - t0), 2),
                               "meshes_after": len(bpy.data.meshes)}
R["tests"]["gc"] = {"counts": gc.get_count(), "thresholds": gc.get_threshold(),
                    "collect_ms": ms(lambda: gc.collect(), reps=3)}
R["rss_mb_peak"] = round(rss_mb(), 1)

with open(OUT, "w", encoding="utf-8") as f:
    json.dump(R, f, ensure_ascii=False, indent=1)
print("[04] wrote", OUT)
print(json.dumps(R, ensure_ascii=False)[:4000])
