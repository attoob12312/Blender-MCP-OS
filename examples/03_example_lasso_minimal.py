# Blender Pilot 03 最小示例: 投影 + 套索圈选 + 背面剔除 + BVH ray_cast 遮挡判定
# headless 运行: blender -b --factory-startup -noaudio --python example_lasso_minimal.py
# 真实视口中: 把虚拟相机矩阵换成 rv3d.perspective_matrix, 套索点换成鼠标轨迹(区域像素坐标),
#             相机位置换成 rv3d.view_matrix.inverted().translation
import bpy, math
import numpy as np
from mathutils.bvhtree import BVHTree

# 场景: 一个球
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob, do_unlink=True)
bpy.ops.mesh.primitive_uv_sphere_add(segments=128, ring_count=64, radius=1.0)
obj = bpy.context.active_object
me = obj.data
N = len(me.vertices)
co = np.empty(N * 3, dtype=np.float32); me.vertices.foreach_get("co", co)
co = co.reshape(-1, 3).astype(np.float64)          # 物体局部坐标(本例物体在原点无变换)
normals = np.empty(N * 3, dtype=np.float32); me.vertices.foreach_get("normal", normals)
normals = normals.reshape(-1, 3).astype(np.float64)

# 虚拟相机: (0,0,4) 看原点, fov_y=50deg, 1920x1080
W, H, CAM = 1920, 1080, np.array([0.0, 0.0, 4.0])
f = 1.0 / math.tan(math.radians(25.0)); aspect = W / H
depth = CAM[2] - co[:, 2]
screen = np.stack([((f / aspect) * co[:, 0] / depth * 0.5 + 0.5) * W,
                   (f * co[:, 1] / depth * 0.5 + 0.5) * H], axis=1)

# 不规则闭合套索(48 点, 像素坐标) —— 真实产品里来自鼠标轨迹
ang = np.linspace(0, 2 * math.pi, 48, endpoint=False)
rad = 150 + 35 * np.sin(3 * ang + 0.7) + 20 * np.cos(5 * ang)
lasso = np.stack([W / 2 + 90 + rad * np.cos(ang), H / 2 + 60 + rad * np.sin(ang)], axis=1)

# 点在多边形内: bbox 预筛 + numpy 向量化射线法
mn, mx = lasso.min(axis=0), lasso.max(axis=0)
cand = np.nonzero((screen[:, 0] >= mn[0]) & (screen[:, 0] <= mx[0]) &
                  (screen[:, 1] >= mn[1]) & (screen[:, 1] <= mx[1]))[0]
x, y = screen[cand, 0], screen[cand, 1]
inside = np.zeros(len(cand), dtype=bool)
for i in range(len(lasso)):
    x1, y1 = lasso[i]; x2, y2 = lasso[(i + 1) % len(lasso)]
    inside ^= ((y1 > y) != (y2 > y)) & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
hit = cand[inside]

# 背面剔除: 法线朝向相机才算正面(不做这步, 本例约 61% 是背面误选)
front = np.einsum("ij,ij->i", normals, CAM - co) > 0
hit_front = hit[front[hit]]

# 遮挡判定: BVH ray_cast 从相机射向每个正面选中点, 命中距离明显更近 = 被挡
dg = bpy.context.evaluated_depsgraph_get()
bvh = BVHTree.FromObject(obj, dg)   # 物体局部空间; 物体有变换时射线需先变换到局部
visible = []
for i in hit_front:
    direction = co[i] - CAM; dist = np.linalg.norm(direction)
    loc, nor, fidx, d = bvh.ray_cast(tuple(CAM), tuple(direction / dist), dist - 1e-4)
    if loc is None or d >= dist - 1e-3:
        visible.append(i)
visible = np.array(visible, dtype=int)

sel = co[visible]
print(f"EXAMPLE verts={N} inside={len(hit)} front={len(hit_front)} visible={len(visible)}")
print(f"EXAMPLE region_center={sel.mean(axis=0).round(4).tolist()}")
print(f"EXAMPLE region_bbox_min={sel.min(axis=0).round(4).tolist()} max={sel.max(axis=0).round(4).tolist()}")
# 区域保存(供连续指令): 存三维索引集 + 权重 + 坐标指纹, 与视角无关
region = {"object": obj.name, "vert_indices": visible.tolist(),
          "saved_vert_count": N, "center": sel.mean(axis=0).tolist()}
print(f"EXAMPLE region_saved_indices={len(region['vert_indices'])}")
