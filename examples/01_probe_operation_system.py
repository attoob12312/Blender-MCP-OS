"""01 模块探针：验证操作枚举、RNA 参数提取、poll、context override、直接数据修改。
运行：blender -b --factory-startup -noaudio --python probe_operation_system.py
输出 JSON 到 stdout 的 PROBE_JSON 行。
"""
import bpy
import json
import collections

result = {"blender_version": bpy.app.version_string}

# 1. 枚举全部操作
cats = {}
total = 0
with_desc = 0
param_counts = []
for cat_name in dir(bpy.ops):
    if cat_name.startswith("_"):
        continue
    cat = getattr(bpy.ops, cat_name)
    ops = [n for n in dir(cat) if not n.startswith("_")]
    if not ops:
        continue
    cats[cat_name] = len(ops)
    total += len(ops)
    for op_name in ops:
        op = getattr(cat, op_name)
        try:
            rna = op.get_rna_type()
        except Exception:
            continue
        if rna.description:
            with_desc += 1
        props = [p for p in rna.properties if p.identifier != "rna_type"]
        param_counts.append(len(props))
result["operator_total"] = total
result["operator_categories"] = dict(sorted(cats.items(), key=lambda kv: -kv[1]))
result["category_count"] = len(cats)
result["operators_with_description"] = with_desc
if param_counts:
    result["param_count_max"] = max(param_counts)
    result["param_count_avg"] = round(sum(param_counts) / len(param_counts), 2)
    result["operators_zero_params"] = sum(1 for c in param_counts if c == 0)

# 2. 抽样一个操作的参数详情（mesh.primitive_cube_add / transform.translate / pose 旋转相关）
def op_detail(cat_name, op_name):
    op = getattr(getattr(bpy.ops, cat_name), op_name)
    rna = op.get_rna_type()
    props = []
    for p in rna.properties:
        if p.identifier == "rna_type":
            continue
        entry = {"identifier": p.identifier, "type": p.type, "name": p.name}
        if hasattr(p, "default"):
            try:
                d = p.default
                entry["default"] = list(d) if hasattr(d, "__len__") and not isinstance(d, str) else d
            except Exception:
                entry["default"] = "unknown"
        if p.type in ("FLOAT", "INT") and hasattr(p, "hard_min"):
            entry["range"] = [p.hard_min, p.hard_max]
        if p.type == "ENUM":
            entry["enum_items"] = [i.identifier for i in p.enum_items][:20]
        props.append(entry)
    return {"idname": f"{cat_name}.{op_name}", "label": rna.name,
            "description": rna.description, "properties": props}

result["samples"] = [
    op_detail("mesh", "primitive_cube_add"),
    op_detail("transform", "translate"),
    op_detail("object", "modifier_add"),
]

# 3. poll() 前置条件实测：edit mode 操作在 object mode 下的 poll 结果
result["poll_test"] = {
    "context_mode": bpy.context.mode,
    "mesh_extrude_region_poll_in_object_mode": bpy.ops.mesh.extrude_region.poll(),
    "object_select_all_poll": bpy.ops.object.select_all.poll(),
}

# 4. 类型系统量级
result["bpy_types_count"] = len([n for n in dir(bpy.types) if not n.startswith("_")])
# 修改器/约束类型枚举
try:
    mod_enum = bpy.types.Modifier.bl_rna.properties["type"].enum_items
    result["modifier_types"] = len(mod_enum)
except Exception as e:
    result["modifier_types"] = f"unknown: {e}"
try:
    con_enum = bpy.types.Constraint.bl_rna.properties["type"].enum_items
    result["constraint_types"] = len(con_enum)
except Exception as e:
    result["constraint_types"] = f"unknown: {e}"

# 5. 直接数据修改 vs bpy.ops：建骨架、姿态旋转骨骼（抬胳膊的底层路径）
bpy.ops.wm.read_factory_settings(use_empty=True)
arm_data = bpy.data.armatures.new("Arm")
arm_obj = bpy.data.objects.new("ArmObj", arm_data)
bpy.context.collection.objects.link(arm_obj)
bpy.context.view_layer.objects.active = arm_obj
bpy.ops.object.mode_set(mode="EDIT")
bone = arm_data.edit_bones.new("upper_arm.L")
bone.head = (0.2, 0, 1.4)
bone.tail = (0.5, 0, 1.4)
bpy.ops.object.mode_set(mode="POSE")
pb = arm_obj.pose.bones["upper_arm.L"]
pb.rotation_mode = "XYZ"
pb.rotation_euler = (0, 0, 1.0472)  # 约 60 度
bpy.context.view_layer.update()
result["pose_bone_test"] = {
    "bone": "upper_arm.L",
    "rotation_euler_z_set": 1.0472,
    "rotation_euler_z_readback": round(pb.rotation_euler.z, 4),
    "matrix_basis_translation": [round(v, 4) for v in pb.matrix_basis.translation],
}

# 6. 直接改网格顶点（拉长一块皮的底层路径）+ 增量回滚
mesh = bpy.data.meshes.new("Skin")
verts = [(x * 0.1, y * 0.1, 0) for y in range(5) for x in range(5)]
faces = []
for y in range(4):
    for x in range(4):
        a = y * 5 + x
        faces.append((a, a + 1, a + 6, a + 5))
mesh.from_pydata(verts, [], faces)
mesh.update()
orig = [tuple(v.co) for v in mesh.vertices]
region = [i for i, v in enumerate(mesh.vertices) if v.co.x >= 0.3]
for i in region:
    mesh.vertices[i].co.x *= 1.5
mesh.update()
stretched_max_x = max(v.co.x for v in mesh.vertices)
for i in region:  # 回滚
    mesh.vertices[i].co = orig[i]
mesh.update()
result["mesh_stretch_test"] = {
    "region_vertex_count": len(region),
    "max_x_before": 0.4,
    "max_x_stretched": round(stretched_max_x, 4),
    "max_x_after_rollback": round(max(v.co.x for v in mesh.vertices), 4),
}

# 7. context override 可用性
result["context_override_available"] = hasattr(bpy.context, "temp_override")

print("PROBE_JSON:" + json.dumps(result, ensure_ascii=False))
