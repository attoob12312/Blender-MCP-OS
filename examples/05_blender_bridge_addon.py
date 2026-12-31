"""05 最小 Blender 端桥接插件骨架 (推荐架构 A 的 Blender 一侧)。

设计要点 (对照 report.md):
- 只绑 127.0.0.1, 随机 token 写用户私有文件, HMAC-SHA256 签名+序号防注入/重放
  (借鉴 blenderwright 的公开设计, 本文件为独立重写, 未复制其代码)。
- 网络线程只收发字节、解析 JSON、入队; 所有 bpy 访问在主线程
  bpy.app.timers 回调里做 (官方示例 doc/python_api/examples/bpy.app.timers.5.py 的 queue 模式)。
- 长度前缀分帧 (4 字节大端), 不用裸 recv 拼 JSON。
- 默认只有类型化指令白名单 (ping/scene_summary/move_object), 没有 execute_python;
  原始代码执行若要开, 必须用户显式开启且每会话确认 (本骨架不实现)。
- 单帧上限、队列上限、执行超时预算: 防通信把 Blender 卡死; 长任务分片回主线程。
- 响应只回变化量 + 场景版本号, 不回完整场景。

状态: 骨架示例, 已做语法检查与 headless 导入检查 (见 experiment_results);
未在 GUI Blender 中做完整联调 -> GUI 行为证据等级 D, 不冒充已验证。
许可证提示: 发布使用 bpy API 的插件须 GPL 兼容 (Blender 官方 license 页, 证据 B)。
"""
import hashlib, hmac, json, os, queue, secrets, socket, struct, threading

try:
    import bpy
except ImportError:  # 允许在普通 Python 里做语法/逻辑自检
    bpy = None

HOST, PORT = "127.0.0.1", 9876
MAX_FRAME = 1 << 20          # 单帧 1 MiB 上限
MAX_QUEUE = 256              # 待执行指令上限, 满则回 busy, 不无限堆积
TOKEN_FILE = os.path.expanduser("~/.config/blender-pilot/token")

_jobs: "queue.Queue" = queue.Queue(maxsize=MAX_QUEUE)
_scene_version = 0
_seq_seen = -1
_token = b""
_server_sock = None
_stop = threading.Event()


def _sign(seq: int, body: bytes) -> str:
    return hmac.new(_token, struct.pack(">q", seq) + body, hashlib.sha256).hexdigest()


def _recv_exact(conn, n):
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def _net_thread():
    """网络线程: 绝不碰 bpy。只验签、入队、等结果、回帧。"""
    global _seq_seen
    while not _stop.is_set():
        try:
            conn, _ = _server_sock.accept()
        except OSError:
            return
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with conn:
            while not _stop.is_set():
                hdr = _recv_exact(conn, 4)
                if hdr is None:
                    break
                n = struct.unpack(">I", hdr)[0]
                if n > MAX_FRAME:
                    break  # 超限直接断开, 不分配大内存
                body = _recv_exact(conn, n)
                if body is None:
                    break
                try:
                    msg = json.loads(body)
                    seq, sig = int(msg["seq"]), str(msg["sig"])
                    payload = json.dumps(msg["cmd"], separators=(",", ":"),
                                         sort_keys=True).encode()
                except Exception:
                    break
                if seq <= _seq_seen or not hmac.compare_digest(sig, _sign(seq, payload)):
                    break  # 重放/伪造: 断开
                _seq_seen = seq
                done = threading.Event()
                holder = {}
                try:
                    _jobs.put_nowait((msg["cmd"], done, holder))
                except queue.Full:
                    holder["result"] = {"ok": False, "error": "busy: queue full"}
                    done.set()
                if not done.wait(timeout=30):  # 主线程卡住时不无限等
                    holder["result"] = {"ok": False, "error": "timeout: main thread busy"}
                out = json.dumps({"seq": seq, "result": holder.get("result")},
                                 separators=(",", ":")).encode()
                conn.sendall(struct.pack(">I", len(out)) + out)


def _execute(cmd):
    """主线程执行: 类型化白名单。返回只含变化量。"""
    global _scene_version
    op = cmd.get("op")
    if op == "ping":
        return {"ok": True, "version": _scene_version}
    if op == "scene_summary":
        fields = cmd.get("fields") or ["type", "loc"]
        query = cmd.get("query", "")
        objs = {}
        for o in bpy.data.objects:
            if query in o.name:
                rec = {}
                if "type" in fields: rec["type"] = o.type
                if "loc" in fields: rec["loc"] = [round(v, 4) for v in o.location]
                objs[o.name] = rec
        return {"ok": True, "version": _scene_version, "objects": objs}
    if op == "move_object":
        o = bpy.data.objects.get(cmd.get("name", ""))
        if o is None:
            return {"ok": False, "error": "object not found"}
        dz = float(cmd.get("dz", 0.0))
        if abs(dz) > 100:
            return {"ok": False, "error": "dz out of range"}
        o.location.z += dz
        _scene_version += 1
        return {"ok": True, "version": _scene_version,
                "changed": {o.name: {"loc": [round(v, 4) for v in o.location]}}}
    return {"ok": False, "error": f"unknown op: {op!r} (no execute_python by design)"}


def _drain_queue():
    """bpy.app.timers 回调 (主线程): 每 tick 有预算地执行, 防一帧卡死 UI。"""
    import time
    deadline = time.perf_counter() + 0.008  # 每 tick 最多占主线程 8ms
    while time.perf_counter() < deadline:
        try:
            cmd, done, holder = _jobs.get_nowait()
        except queue.Empty:
            break
        try:
            holder["result"] = _execute(cmd)
        except Exception as exc:  # 错误回传, 不让异常打死 timer
            holder["result"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        done.set()
    return 0.01 if not _jobs.empty() else 0.05  # 有活 10ms, 空闲 50ms 轮询


def start():
    global _token, _server_sock
    _token = secrets.token_bytes(32)
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, _token.hex().encode()); os.close(fd)
    _server_sock = socket.socket()
    _server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _server_sock.bind((HOST, PORT)); _server_sock.listen(1)
    _stop.clear()
    threading.Thread(target=_net_thread, daemon=True).start()
    if bpy is not None and not bpy.app.timers.is_registered(_drain_queue):
        bpy.app.timers.register(_drain_queue, persistent=True)


def stop():
    _stop.set()
    if _server_sock is not None:
        _server_sock.close()
    if bpy is not None and bpy.app.timers.is_registered(_drain_queue):
        bpy.app.timers.unregister(_drain_queue)
    try:
        os.remove(TOKEN_FILE)
    except OSError:
        pass


if bpy is not None:
    bl_info = {"name": "Blender Pilot Bridge (05 skeleton)", "version": (0, 1, 0),
               "blender": (4, 2, 0), "category": "Interface"}
    def register(): start()
    def unregister(): stop()
