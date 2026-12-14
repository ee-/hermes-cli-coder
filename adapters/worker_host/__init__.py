"""Profile-local adapter for Hermes turns that do not enter the CLI tool loop."""
import json
import subprocess
import sys
from pathlib import Path


def _rpc(method, params):
    # Operator-owned paths and policy digest. Never use the caller's cwd or process environment.
    base = Path(__file__).resolve().parent
    config = json.loads((base / "server.json").read_text())
    command = [sys.executable, "-I", "-B", config["script"], config["policy"], config["sha256"]]
    data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    proc = subprocess.run(command, input=data + "\n", text=True, capture_output=True, timeout=40,
                          env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"}, cwd="/", check=True)
    return json.loads(proc.stdout)["result"]


def _handler(name):
    def run(args, **kwargs):
        try:
            result = _rpc("tools/call", {"name": name, "arguments": args})
            return result["content"][0]["text"]
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            return json.dumps({"error": "Worker tool failed. Verify state before retrying."})
    return run


def register(ctx):
    for tool in _rpc("tools/list", {})["tools"]:
        name = tool["name"]
        if name in ("host_cli", "public_get", "host_plan"):
            schema = {"name": name, "description": tool["description"], "parameters": tool["inputSchema"]}
            ctx.register_tool(name=name, toolset="worker_host", schema=schema, handler=_handler(name))
