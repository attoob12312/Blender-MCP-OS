#!/usr/bin/env python3
"""05 实验2: 官方 MCP Python SDK 最小 Client 计时。
起 05_minimal_mcp_server.py (stdio), 测 initialize / tools/list / tools/call 延迟与消息体积。
用法: pip install "mcp>=1.26,<2" && python3 05_minimal_mcp_client_bench.py [--json out.json]
证据等级 A: 本机实测, 不含 LLM 推理、不含 Blender 执行。
"""
import argparse, asyncio, json, os, statistics, sys, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__))

def stats(samples_ms):
    s = sorted(samples_ms)
    return {"n": len(s), "median_ms": round(statistics.median(s), 4),
            "p95_ms": round(s[int(len(s) * 0.95) - 1], 4), "min_ms": round(s[0], 4)}

async def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json"); args = ap.parse_args()
    params = StdioServerParameters(command=sys.executable,
                                   args=[os.path.join(HERE, "05_minimal_mcp_server.py")])
    result = {"experiment": "MCP Python SDK stdio client vs minimal FastMCP server",
              "evidence_level": "A", "python": sys.version.split()[0]}
    t_spawn = time.perf_counter()
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            t0 = time.perf_counter()
            init = await session.initialize()
            result["spawn_plus_initialize_ms"] = round((time.perf_counter() - t_spawn) * 1000, 3)
            result["initialize_ms"] = round((time.perf_counter() - t0) * 1000, 3)
            result["protocol_version"] = str(init.protocolVersion)
            result["server_info"] = {"name": init.serverInfo.name, "version": init.serverInfo.version}

            tools = await session.list_tools()
            result["tools"] = [t.name for t in tools.tools]
            result["tools_list_json_bytes"] = len(tools.model_dump_json().encode())
            samples = []
            for _ in range(100):
                t0 = time.perf_counter(); await session.list_tools()
                samples.append((time.perf_counter() - t0) * 1000)
            result["tools_list"] = stats(samples)

            ping = await session.call_tool("ping", {})
            result["ping_result_text"] = ping.content[0].text if ping.content else ""
            samples = []
            for _ in range(200):
                t0 = time.perf_counter(); await session.call_tool("ping", {})
                samples.append((time.perf_counter() - t0) * 1000)
            result["tools_call_ping"] = stats(samples)

            samples = []
            for _ in range(200):
                t0 = time.perf_counter()
                await session.call_tool("move_object", {"name": "Cube.000", "dz": 0.001})
                samples.append((time.perf_counter() - t0) * 1000)
            result["tools_call_move_object"] = stats(samples)

            full = await session.call_tool("scene_summary", {})
            delta = await session.call_tool("scene_delta", {"since_version": 0})
            one = await session.call_tool("scene_summary", {"query": "Cube.000"})
            def nbytes(r): return sum(len(c.text.encode()) for c in r.content if hasattr(c, "text"))
            result["scene_summary_100_objects_bytes"] = nbytes(full)
            result["scene_summary_1_object_bytes"] = nbytes(one)
            result["scene_delta_bytes"] = nbytes(delta)

            res = await session.list_resources()
            result["resources"] = [str(r.uri) for r in res.resources]
            prompts = await session.list_prompts()
            result["prompts"] = [p.name for p in prompts.prompts]
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh: fh.write(text + "\n")

if __name__ == "__main__":
    asyncio.run(main())
