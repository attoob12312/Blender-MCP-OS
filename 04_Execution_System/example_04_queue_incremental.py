"""Blender Pilot 04 最小示例：非阻塞任务队列 + 主线程提交 + 增量回滚。

在 Blender 内运行（GUI 或 --background 均可）：
    blender --background --factory-startup --python example_04_queue_incremental.py

设计要点（证据等级见 report.md）：
- 外部线程只允许 submit()（纯 queue 操作，不碰 bpy）；真正执行只发生在
  主线程 drain() 里。GUI 下由 bpy.app.timers 周期调用 drain；
  headless 下 timers 不触发（实测 A），需脚本自己同步 drain。
- 同 coalesce_key 的参数类指令只保留最新一条（连续拖动/连说"再高一点"
  时旧参数直接作废）；generation 代号让新指令打断旧的长任务。
- drain 带时间预算，超时把剩余任务留到下一 tick，避免冻住界面。
- IncrementalRegionEdit 只保存受影响顶点的索引/原始坐标/权重，
  参数化重放：current = base + weight * amplitude * direction。
  "减半/恢复"只是换 amplitude 重算，不累积浮点漂移，不复制整网格。
"""
import queue
import threading
import time

import bpy
import numpy as np


# ---------------------------------------------------------------- 任务队列
class CommandQueue:
    """线程安全的指令队列。submit 可在任意线程调用；drain 只能在主线程。"""

    def __init__(self):
        self._q = queue.Queue()
        self._lock = threading.Lock()
        self._generation = 0          # 新指令打断旧指令：代号递增，旧代作废
        self._pending_coalesce = {}   # coalesce_key -> 最新任务（旧的被覆盖）
        self.stats = {"submitted": 0, "executed": 0, "coalesced": 0,
                      "stale_dropped": 0, "errors": 0}

    def submit(self, fn, *, coalesce_key=None, interrupt=False):
        """任意线程可调用。fn 必须是不碰 bpy 的闭包构造，或只在主线程执行的函数。"""
        with self._lock:
            if interrupt:
                self._generation += 1
            gen = self._generation
            self.stats["submitted"] += 1
            if coalesce_key is not None:
                if coalesce_key in self._pending_coalesce:
                    self.stats["coalesced"] += 1
                self._pending_coalesce[coalesce_key] = (gen, fn)
                return gen
        self._q.put((gen, fn))
        return gen

    def drain(self, budget_ms=8.0):
        """主线程调用：执行队列任务直到预算耗尽。返回 (执行数, 是否还有剩余)。"""
        deadline = time.perf_counter() + budget_ms / 1000.0
        done = 0
        while True:
            item = None
            with self._lock:
                if self._pending_coalesce:
                    # 参数类指令优先且只执行最新值
                    key = next(iter(self._pending_coalesce))
                    item = self._pending_coalesce.pop(key)
            if item is None:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    return done, False
            gen, fn = item
            if gen != self._generation:
                self.stats["stale_dropped"] += 1
                continue
            try:
                fn()
                self.stats["executed"] += 1
                done += 1
            except Exception as exc:  # 单条失败不拖垮队列；回滚由任务自己负责
                self.stats["errors"] += 1
                print(f"[04] command failed, queue continues: {exc!r}")
            if time.perf_counter() >= deadline:
                return done, True

    def start_timer(self, interval=0.01):
        """GUI 下注册 timers 周期 drain。headless 下 timers 不触发（实测），
        返回 False 提醒调用方改走同步 drain。"""
        if bpy.app.background:
            return False

        def _tick():
            self.drain(budget_ms=8.0)
            return interval  # 返回 float = 下次间隔；返回 None = 注销

        if not bpy.app.timers.is_registered(_tick):
            bpy.app.timers.register(_tick, first_interval=interval, persistent=True)
        self._tick = _tick
        return True


# ---------------------------------------------------------------- 增量编辑
class IncrementalRegionEdit:
    """局部顶点位移的增量状态：只存受影响顶点，不复制整网格/整场景。

    内存 = 受影响数 * (索引4B + 原始坐标12B + 权重4B) = 20B/顶点。
    参数化重放使"再高一点/减半/恢复"都是一次 apply(amplitude)。
    """

    def __init__(self, obj, indices, weights, direction=(0.0, 0.0, 1.0)):
        self.obj_name = obj.name
        self.mesh_name = obj.data.name
        self.indices = np.asarray(indices, dtype=np.int32)
        self.weights = np.asarray(weights, dtype=np.float32)
        self.direction = np.asarray(direction, dtype=np.float32)
        n = len(obj.data.vertices)
        buf = np.empty(n * 3, dtype=np.float32)
        # position 属性 foreach 是快路径（实测 1M 顶点 ~1ms），
        # vertices.foreach_get/set 慢两个数量级（实测 ~105/325ms），勿用。
        obj.data.attributes["position"].data.foreach_get("vector", buf)
        self.base = buf.reshape(-1, 3)[self.indices].copy()  # 仅受影响顶点
        self.vertex_count_at_capture = n
        self.increments = []   # 参数历史，如 [0.1, 0.1]，支持"刚才的幅度减半"
        self.amplitude = 0.0
        self._full_buf = np.empty(n * 3, dtype=np.float32)  # 复用，避免重复分配

    @property
    def snapshot_bytes(self):
        return int(self.indices.nbytes + self.weights.nbytes + self.base.nbytes)

    def _resolve_mesh(self):
        """每次按名字重新解析，避免 undo/删对象后持有失效指针（ReferenceError）。"""
        obj = bpy.data.objects.get(self.obj_name)
        if obj is None or obj.data is None or obj.data.name != self.mesh_name:
            raise RuntimeError("target object/mesh gone or replaced; region invalid")
        if len(obj.data.vertices) != self.vertex_count_at_capture:
            raise RuntimeError("topology changed; region indices invalid, re-capture needed")
        return obj.data

    def apply(self, amplitude, *, update_depsgraph=False):
        mesh = self._resolve_mesh()
        pos = mesh.attributes["position"].data
        pos.foreach_get("vector", self._full_buf)
        coords = self._full_buf.reshape(-1, 3)
        coords[self.indices] = (self.base
                                + self.weights[:, None] * float(amplitude) * self.direction)
        pos.foreach_set("vector", self._full_buf)
        mesh.update()  # 只标脏几何，不主动刷 depsgraph（视口下一帧自然更新）
        self.amplitude = float(amplitude)
        if update_depsgraph:
            bpy.context.view_layer.update()
        return self.amplitude

    def add_increment(self, delta):
        self.increments.append(float(delta))
        return self.apply(sum(self.increments))

    def halve_last_increment(self):
        if not self.increments:
            return self.amplitude
        self.increments[-1] *= 0.5
        return self.apply(sum(self.increments))

    def restore(self):
        self.increments.clear()
        return self.apply(0.0)


# ---------------------------------------------------------------- 演示
def demo():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=99, y_subdivisions=99, size=2.0)
    obj = bpy.context.active_object
    n = len(obj.data.vertices)
    buf = np.empty(n * 3, dtype=np.float32)
    obj.data.vertices.foreach_get("co", buf)
    coords = buf.reshape(-1, 3)
    r = np.hypot(coords[:, 0], coords[:, 1])
    mask = r < 0.3
    weights = np.clip(1.0 - r[mask] / 0.3, 0.0, 1.0) ** 2  # 平滑衰减
    edit = IncrementalRegionEdit(obj, np.nonzero(mask)[0], weights)
    print(f"[04] verts={n} affected={mask.sum()} snapshot={edit.snapshot_bytes}B "
          f"full_coords={n*12}B")

    q = CommandQueue()
    print(f"[04] timer_started={q.start_timer()} background={bpy.app.background}")

    # 模拟外部线程连发参数指令：100 条只执行最新 1 条（合并）
    def worker():
        for i in range(100):
            amp = 0.001 * (i + 1)
            q.submit(lambda a=amp: edit.apply(a), coalesce_key="raise")
    t = threading.Thread(target=worker)
    t.start(); t.join()
    q.drain(budget_ms=1000)
    print(f"[04] after coalesce amp={edit.amplitude:.3f} stats={q.stats}")

    # 连续操作场景：抬高 -> 再高 -> 刚才幅度减半 -> 恢复最初
    edit.restore()
    for label, fn in [("抬高一点", lambda: edit.add_increment(0.1)),
                      ("再高一点", lambda: edit.add_increment(0.1)),
                      ("刚才幅度减半", edit.halve_last_increment),
                      ("恢复最初", edit.restore)]:
        t0 = time.perf_counter()
        amp = fn()
        print(f"[04] {label}: amplitude={amp:.3f} "
              f"apply={1000*(time.perf_counter()-t0):.2f}ms")

    # 失败回滚：任务中途抛错 -> 恢复到任务前幅度，队列继续
    edit.add_increment(0.1)
    before = edit.amplitude

    def failing():
        edit.apply(0.5)
        raise RuntimeError("simulated failure mid-apply")
    try:
        failing()
    except RuntimeError:
        edit.apply(before)
    print(f"[04] rollback ok amplitude={edit.amplitude:.3f} (expected {before:.3f})")


if __name__ == "__main__":
    demo()
