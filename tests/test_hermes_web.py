import importlib.util
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location("web", Path(__file__).parents[1] / "scripts" / "hermes_web.py")
web = importlib.util.module_from_spec(spec)
spec.loader.exec_module(web)


def request(name, args, dispatch, enabled=web.WEB):
    msg = {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    return web.respond(msg, enabled, dispatch)["result"]


@pytest.mark.parametrize("name,args", [
    ("terminal", {"command": "echo no"}),
    ("web_search", {"query": ""}),
    ("web_extract", {"urls": ["file:///etc/example"]}),
    ("web_extract", {"urls": ["https://example.com"] * 6}),
])
def test_no_shell_or_unsafe_input(name, args):
    dispatch = Mock()
    assert request(name, args, dispatch)["isError"]
    dispatch.assert_not_called()


def test_disabled_tools_and_backend_errors():
    dispatch = Mock(side_effect=RuntimeError("sensitive"))
    assert request("web_search", {"query": "hi"}, dispatch, set())["isError"]
    dispatch.assert_not_called()
    assert "sensitive" not in str(request("web_search", {"query": "hi"}, dispatch))
    dispatch = Mock(return_value='{"error":"sensitive"}')
    assert "sensitive" not in str(request("web_search", {"query": "hi"}, dispatch))


def test_hermes_dispatch_limits_arguments():
    dispatch = Mock(return_value=json.dumps({"results": ["example"]}))
    assert not request("web_search", {"query": "docs", "env": "ignored"}, dispatch)["isError"]
    dispatch.assert_called_once_with("web_search", {"query": "docs", "limit": 5})
    urls = ["https://example.com/"]
    assert not request("web_extract", {"urls": urls}, dispatch)["isError"]
    dispatch.assert_called_with("web_extract", {"urls": urls, "char_limit": 12000})


def test_handshake_and_notifications():
    assert web.respond({"method": "notifications/initialized"}, {}, None) is None
    result = web.respond({"method": "initialize", "id": 1}, {}, None)["result"]
    assert result["capabilities"] == {"tools": {}}
    assert web.respond({"method": "tools/list", "id": 2}, {}, None)["result"]["tools"] == []


def test_isolated_process_starts_with_clean_profile(tmp_path):
    import os
    import subprocess
    import sys

    for name in ("agent", "hermes_cli", "tools"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").touch()
    (tmp_path / "agent/skill_utils.py").write_text("parse_config_string_list = lambda _: []")
    (tmp_path / "hermes_cli/config.py").write_text("load_config_readonly = lambda: {}")
    (tmp_path / "tools/calls.py").write_text("handle_function_call = lambda *_: '{}'")
    (tmp_path / "tools/schemas.py").write_text("""
import os, json
from pathlib import Path
assert 'CUSTOM_APP_SECRET' not in os.environ
assert 'API_KEY' not in os.environ
profile = Path(os.environ['HERMES_HOME'])
assert profile == Path.home() / '.hermes'
assert not (profile / '.env').exists()
assert json.loads((profile / 'config.yaml').read_text())['web']['extract_backend'] == 'example'
def get_tool_definitions(**kwargs):
    assert kwargs['enabled_toolsets'] == ['web']
    return [{'function': {'name': n}} for n in ('terminal', 'web_search', 'web_extract')]
""")
    proc = subprocess.run(
        [sys.executable, "-I", "-B", web.__file__, str(tmp_path), "example"],
        input='{"id":1,"method":"tools/list"}\n', text=True, capture_output=True, check=True,
        env=dict(os.environ, CUSTOM_APP_SECRET="sentinel", API_KEY="sentinel"), timeout=10,
    )
    assert {x["name"] for x in json.loads(proc.stdout)["result"]["tools"]} == web.WEB
    assert "sentinel" not in proc.stdout + proc.stderr
