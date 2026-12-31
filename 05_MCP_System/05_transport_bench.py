#!/usr/bin/env python3
"""05 实验1: 本地传输往返延迟 (TCP newline / TCP length-prefix / Unix socket / stdio 子进程)
纯标准库。用法: python3 05_transport_bench.py [--json out.json]
证据等级 A: 本机实测 (loopback, 无 Blender, 无网络)。
"""
import argparse, json, os, socket, statistics, struct, subprocess, sys, tempfile, threading, time

def stats(samples_ms):
    s = sorted(samples_ms)
    return {"n": len(s), "median_ms": round(statistics.median(s), 4),
            "p95_ms": round(s[int(len(s) * 0.95) - 1], 4),
            "min_ms": round(s[0], 4), "mean_ms": round(statistics.mean(s), 4)}

def payload(size):
    base = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "move_object", "arguments": {"name": "Cube", "dz": 0.1, "pad": ""}}}
    raw = json.dumps(base, separators=(",", ":")).encode()
    if len(raw) < size:
        base["params"]["arguments"]["pad"] = "x" * (size - len(raw))
        raw = json.dumps(base, separators=(",", ":")).encode()
    return raw

def echo_server_tcp(mode):
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0)); srv.listen(1); port = srv.getsockname()[1]
    def run():
        conn, _ = srv.accept(); conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        buf = b""
        while True:
            data = conn.recv(65536)
            if not data: break
            buf += data
            while True:
                if mode == "newline":
                    i = buf.find(b"\n")
                    if i < 0: break
                    msg, buf = buf[:i], buf[i+1:]
                    conn.sendall(msg + b"\n")
                else:
                    if len(buf) < 4: break
                    n = struct.unpack(">I", buf[:4])[0]
                    if len(buf) < 4 + n: break
                    msg, buf = buf[4:4+n], buf[4+n:]
                    conn.sendall(struct.pack(">I", n) + msg)
        conn.close(); srv.close()
    threading.Thread(target=run, daemon=True).start()
    return port

def bench_tcp(mode, sizes):
    port = echo_server_tcp(mode)
    c = socket.create_connection(("127.0.0.1", port))
    c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    f = c.makefile("rb")
    out = {}
    for size, n in sizes:
        msg = payload(size); samples = []
        for _ in range(20):  # warmup
            if mode == "newline": c.sendall(msg + b"\n"); f.readline()
            else:
                c.sendall(struct.pack(">I", len(msg)) + msg)
                hdr = f.read(4); f.read(struct.unpack(">I", hdr)[0])
        for _ in range(n):
            t0 = time.perf_counter()
            if mode == "newline": c.sendall(msg + b"\n"); f.readline()
            else:
                c.sendall(struct.pack(">I", len(msg)) + msg)
                hdr = f.read(4); f.read(struct.unpack(">I", hdr)[0])
            samples.append((time.perf_counter() - t0) * 1000)
        out[str(len(msg))] = stats(samples)
    c.close(); return out

def bench_unix(sizes):
    path = os.path.join(tempfile.mkdtemp(), "bench.sock")
    srv = socket.socket(socket.AF_UNIX); srv.bind(path); srv.listen(1)
    def run():
        conn, _ = srv.accept(); buf = b""
        while True:
            data = conn.recv(65536)
            if not data: break
            buf += data
            while b"\n" in buf:
                msg, buf = buf.split(b"\n", 1); conn.sendall(msg + b"\n")
        conn.close(); srv.close()
    threading.Thread(target=run, daemon=True).start()
    c = socket.socket(socket.AF_UNIX); c.connect(path); f = c.makefile("rb")
    out = {}
    for size, n in sizes:
        msg = payload(size); samples = []
        for _ in range(20): c.sendall(msg + b"\n"); f.readline()
        for _ in range(n):
            t0 = time.perf_counter(); c.sendall(msg + b"\n"); f.readline()
            samples.append((time.perf_counter() - t0) * 1000)
        out[str(len(msg))] = stats(samples)
    c.close(); return out

STDIO_CHILD = "import sys\nfor line in sys.stdin.buffer:\n    sys.stdout.buffer.write(line); sys.stdout.buffer.flush()\n"

def bench_stdio(sizes):
    p = subprocess.Popen([sys.executable, "-c", STDIO_CHILD],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    out = {}
    for size, n in sizes:
        msg = payload(size); samples = []
        for _ in range(20):
            p.stdin.write(msg + b"\n"); p.stdin.flush(); p.stdout.readline()
        for _ in range(n):
            t0 = time.perf_counter()
            p.stdin.write(msg + b"\n"); p.stdin.flush(); p.stdout.readline()
            samples.append((time.perf_counter() - t0) * 1000)
        out[str(len(msg))] = stats(samples)
    p.stdin.close(); p.wait(timeout=5); return out

def bench_json_codec():
    out = {}
    for size in (200, 10240, 102400, 1048576):
        msg = payload(size); n = 2000 if size <= 10240 else 200
        t0 = time.perf_counter()
        for _ in range(n): json.loads(msg)
        loads_ms = (time.perf_counter() - t0) * 1000 / n
        obj = json.loads(msg)
        t0 = time.perf_counter()
        for _ in range(n): json.dumps(obj, separators=(",", ":"))
        dumps_ms = (time.perf_counter() - t0) * 1000 / n
        out[str(size)] = {"loads_ms_per_msg": round(loads_ms, 4), "dumps_ms_per_msg": round(dumps_ms, 4), "n": n}
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json"); args = ap.parse_args()
    sizes = [(200, 1000), (10240, 500), (102400, 200)]
    result = {"experiment": "local transport round-trip echo, JSON-RPC-shaped payload",
              "evidence_level": "A", "python": sys.version.split()[0],
              "platform": sys.platform, "note": "loopback only; echo server returns payload unchanged; no Blender, no LLM",
              "tcp_newline": bench_tcp("newline", sizes),
              "tcp_length_prefix": bench_tcp("length", sizes),
              "unix_socket_newline": bench_unix(sizes) if hasattr(socket, "AF_UNIX") else "unavailable",
              "stdio_subprocess_newline": bench_stdio(sizes),
              "json_codec": bench_json_codec()}
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh: fh.write(text + "\n")

if __name__ == "__main__":
    main()
