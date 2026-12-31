"""05 实验3: 在 Blender 内测场景序列化体积/耗时 + background 下 timers 是否触发。
用法: blender --background --factory-startup --python 05_blender_scene_size_bench.py -- out.json
证据等级 A: Blender 5.3.1 headless 实测。对象为 bpy.data 直建的空网格物体,
不代表真实工程场景; 结论只用于量级比较 (完整 vs 摘要 vs 增量)。
"""
import json, sys, time
import bpy

def make_objects(n):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new("SharedMesh")
    for i in range(n):
        o = bpy.data.objects.new(f"Cube.{i:04d}", mesh)
        o.location = (float(i % 50), float(i // 50), 0.0)
        bpy.context.scene.collection.objects.link(o)

def full_record(o):
    return {"name": o.name, "type": o.type,
            "location": list(o.location), "rotation_euler": list(o.rotation_euler),
            "scale": list(o.scale), "dimensions": list(o.dimensions),
            "matrix_world": [list(r) for r in o.matrix_world],
            "materials": [s.material.name if s.material else None for s in o.material_slots],
            "modifiers": [{"name": m.name, "type": m.type} for m in o.modifiers],
            "vertices": len(o.data.vertices) if o.type == "MESH" else None,
            "polygons": len(o.data.polygons) if o.type == "MESH" else None,
            "parent": o.parent.name if o.parent else None,
            "hide_viewport": o.hide_viewport, "hide_render": o.hide_render}

def summary_record(o):
    return {"type": o.type, "loc": [round(v, 3) for v in o.location]}

def measure(fn, repeat=5):
    best, payload = None, None
    for _ in range(repeat):
        t0 = time.perf_counter()
        payload = json.dumps(fn(), separators=(",", ":")).encode()
        dt = (time.perf_counter() - t0) * 1000
        best = dt if best is None else min(best, dt)
    return {"bytes": len(payload), "serialize_best_ms": round(best, 3)}

def main():
    out_path = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else None
    result = {"experiment": "Blender scene serialization size/time + background timer check",
              "evidence_level": "A", "blender_version": bpy.app.version_string,
              "background": bpy.app.background, "scenes": {}}
    for n in (10, 100, 1000):
        make_objects(n)
        objs = list(bpy.data.objects)
        result["scenes"][str(n)] = {
            "full_all_objects": measure(lambda: {"objects": [full_record(o) for o in objs]}),
            "summary_all_objects": measure(lambda: {"objects": {o.name: summary_record(o) for o in objs}}),
            "summary_one_object_query": measure(lambda: {"objects": {objs[0].name: summary_record(objs[0])}}),
            "delta_one_object_changed": measure(lambda: {"version": 42, "changed": {objs[0].name: summary_record(objs[0])}}),
            "tool_call_move_envelope": measure(lambda: {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "move_object", "arguments": {"name": objs[0].name, "dz": 0.1}}}),
        }
    # background 模式下 bpy.app.timers 是否触发
    fired = []
    def cb():
        fired.append(time.time()); return None
    bpy.app.timers.register(cb, first_interval=0.0)
    result["timer_registered_in_background"] = bpy.app.timers.is_registered(cb)
    time.sleep(0.5)
    result["timer_fired_during_0.5s_sleep_in_background"] = len(fired) > 0
    if bpy.app.timers.is_registered(cb):
        bpy.app.timers.unregister(cb)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print("RESULT_JSON_BEGIN"); print(text); print("RESULT_JSON_END")
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh: fh.write(text + "\n")

main()
