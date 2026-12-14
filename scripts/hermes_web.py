"""Optional stdio MCP adapter for the host's two Hermes web tools. Run with python -I."""
import contextlib
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

WEB = frozenset({"web_search", "web_extract"})


def host_tools(root, home, extract_backend):
    if not root.is_absolute() or not (root / "tools" / "schemas.py").is_file():
        raise ValueError("Expected an absolute Hermes Agent source directory")
    os.chdir(root)
    sys.path.insert(0, str(root))
    # A fresh, keyless profile. Never discover the gateway's .env, plugins or credentials.
    profile = home / ".hermes"
    profile.mkdir(mode=0o700)
    (profile / "config.yaml").write_text(
        json.dumps({"web": {"extract_backend": extract_backend}}), encoding="utf-8"
    )
    system_root = os.environ.get("SYSTEMROOT")
    os.environ.clear()
    if system_root:
        os.environ["SYSTEMROOT"] = system_root
    os.environ.update(PATH=os.defpath, HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(profile),
                      HERMES_QUIET="1", HERMES_REDACT_SECRETS="true")
    from agent.skill_utils import parse_config_string_list
    from hermes_cli.config import load_config_readonly
    from tools.calls import handle_function_call
    from tools.schemas import get_tool_definitions

    agent = load_config_readonly().get("agent") or {}
    disabled = parse_config_string_list(agent.get("disabled_toolsets"))
    defs = get_tool_definitions(enabled_toolsets=["web"], disabled_toolsets=disabled, quiet_mode=True)
    tools = {}
    for item in defs:
        fn = item.get("function", {})
        name = fn.get("name")
        if name in WEB:
            fields = {"query": {"type": "string"}} if name == "web_search" else {
                "urls": {"type": "array", "items": {"type": "string"}, "maxItems": 5}
            }
            tools[name] = {
                "name": name, "description": fn.get("description", ""),
                "inputSchema": {"type": "object", "properties": fields, "required": list(fields)},
            }
    return tools, handle_function_call


def call(name, args, dispatch):
    if name == "web_search":
        query = args.get("query")
        if not isinstance(query, str) or not 0 < len(query.strip()) <= 1024:
            raise ValueError
        allowed = {"query": query, "limit": 5}
    elif name == "web_extract":
        urls = args.get("urls")
        if not isinstance(urls, list) or not 1 <= len(urls) <= 5 or not all(
            isinstance(u, str) and len(u) <= 2048 and u.startswith(("https://", "http://")) for u in urls
        ):
            raise ValueError
        allowed = {"urls": urls, "char_limit": 12000}
    else:
        raise ValueError
    # The host owns backend selection, URL checks and authentication.
    output = dispatch(name, allowed)
    parsed = json.loads(output)
    if not isinstance(parsed, dict) or parsed.get("error") or parsed.get("success") is False:
        raise ValueError
    return output[:64000]


def respond(msg, tools, dispatch):
    if not isinstance(msg, dict) or "id" not in msg:
        return None
    response = {"jsonrpc": "2.0", "id": msg["id"]}
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        supported = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
        version = params.get("protocolVersion")
        response["result"] = {
            "protocolVersion": version if version in supported else supported[0],
            "serverInfo": {"name": "hermes-web", "version": "1"},
            "capabilities": {"tools": {}},
        }
    elif method == "ping":
        response["result"] = {}
    elif method == "tools/list":
        response["result"] = {"tools": list(tools.values())}
    elif method == "tools/call":
        try:
            name = params.get("name")
            if name not in tools:
                raise ValueError
            text = call(name, params.get("arguments", {}), dispatch)
            failed = False
        except Exception:  # noqa: BLE001 - never return raw backend exceptions on the wire
            text = "Web tool unavailable, invalid input or host policy denied the request."
            failed = True
        response["result"] = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        response["error"] = {"code": -32601, "message": "Method not found"}
    return response


def main():
    if not sys.flags.isolated or len(sys.argv) != 3:
        raise SystemExit("Run python -I hermes_web.py /absolute/hermes-agent EXTRACT_BACKEND")
    wire = sys.stdout
    logging.disable(logging.CRITICAL)
    with (tempfile.TemporaryDirectory() as home, open(os.devnull, "w") as sink,
          contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink)):
        tools, dispatch = host_tools(Path(sys.argv[1]), Path(home), sys.argv[2])
        for line in sys.stdin:
            try:
                reply = respond(json.loads(line), tools, dispatch)
            except (TypeError, ValueError, AttributeError):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid message"}}
            if reply is not None:
                print(json.dumps(reply), file=wire, flush=True)


if __name__ == "__main__":
    main()
