#!/usr/bin/env python3
"""05 最小 MCP Server 示例 (官方 Python SDK v1.x, FastMCP, stdio 传输)。

这是 Blender Pilot 推荐架构里「外部 MCP Server」一侧的骨架:
- 对 AI Host/Client 说 MCP (JSON-RPC 2.0 over stdio)
- 对 Blender 说本地 TCP (长度前缀 JSON, HMAC 签名) -- 本示例用内存假场景代替,
  真实桥接见 05_blender_bridge_addon.py 与 report.md 架构 A。
- 工具面刻意小: ping / scene_summary(按需字段) / move_object(类型化指令) /
  scene_delta(只传变化)。默认不提供 execute_python。

运行:  pip install "mcp>=1.26,<2" && python3 05_minimal_mcp_server.py   (stdio, 等待 Client)
自检:  python3 05_minimal_mcp_client_bench.py   (起本 server 并计时)
证据等级: A (2026-12-31 本机以 mcp 1.30.0 实测 tools/list + tools/call)
注意: stdio 传输下 stdout 是协议通道, 日志只能写 stderr。
"""
import os, resource, sys, time
from mcp.server.fastmcp import FastMCP

# log_level 默认 INFO 会每请求往 stderr 打一行; 极低延迟/空闲目标下关到 WARNING
mcp = FastMCP("blender-pilot-minimal", log_level="WARNING")

# 假场景: 真实实现中这里是到 Blender 插件的 socket 客户端 + 本地缓存/版本号
_SCENE = {f"Cube.{i:03d}": {"type": "MESH", "loc": [float(i), 0.0, 0.0]} for i in range(100)}
_VERSION = 0
_CHANGED = {}  # name -> 最新状态, 供增量读取

@mcp.tool()
def ping() -> dict:
    """连通性检查, 返回 server 进程信息与峰值 RSS (KB, Linux ru_maxrss)。"""
    return {"ok": True, "pid": os.getpid(), "time": time.time(),
            "maxrss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}

@mcp.tool()
def scene_summary(fields: list[str] | None = None, query: str = "") -> dict:
    """按需读取场景摘要: 只返回请求的字段, 可用 query 按名字过滤。不传完整场景。"""
    fields = fields or ["type", "loc"]
    objs = {n: {k: v[k] for k in fields if k in v}
            for n, v in _SCENE.items() if query in n}
    return {"version": _VERSION, "count": len(objs), "objects": objs}

@mcp.tool()
def move_object(name: str, dz: float) -> dict:
    """类型化指令示例: 本地校验后执行, 只回变化量, 不回完整场景。"""
    global _VERSION
    if name not in _SCENE:
        return {"ok": False, "error": f"object not found: {name}"}
    if abs(dz) > 100:
        return {"ok": False, "error": "dz out of range [-100, 100]"}
    _SCENE[name]["loc"][2] += dz
    _VERSION += 1
    _CHANGED[name] = dict(_SCENE[name])
    return {"ok": True, "version": _VERSION, "changed": {name: _SCENE[name]}}

@mcp.tool()
def scene_delta(since_version: int) -> dict:
    """增量读取: 只返回 since_version 之后变化的对象 (示例实现为全量 changed 表)。"""
    return {"version": _VERSION, "since": since_version, "changed": _CHANGED}

@mcp.resource("blender://scene/summary")
def scene_summary_resource() -> str:
    """Resource 示例: 应用驱动的只读上下文 (区别于模型驱动的 Tool)。"""
    return f"objects={len(_SCENE)} version={_VERSION}"

@mcp.prompt()
def raise_selected(amount: str = "0.1") -> str:
    """Prompt 示例: 用户驱动的模板。"""
    return f"把当前选中的物体沿 Z 轴抬高 {amount} 米, 只调用 move_object, 不要读取完整场景。"

if __name__ == "__main__":
    print("blender-pilot-minimal MCP server on stdio", file=sys.stderr)
    mcp.run(transport="stdio")
