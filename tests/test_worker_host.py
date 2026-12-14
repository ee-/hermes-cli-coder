import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

script = Path(__file__).parents[1] / "scripts" / "worker_host.py"
spec = importlib.util.spec_from_file_location("worker_host", script)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


@pytest.mark.parametrize("url", ["http://example.org", "https://127.0.0.1", "https://localhost:8000",
                                  "https://user:pw@test.org", "https://a.org\\@example.org", "file:///tmp/x"])
def test_bad_url(url):
    with pytest.raises(ValueError):
        host.public_get(url)


def test_dns_rebinding():
    with patch.object(host.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("169.254.169.254", 443))]), \
         pytest.raises(ValueError):
        host.public_get("https://example.org/")


def test_no_injection_or_secret_file(tmp_path):
    rule = {"argv": ["/usr/bin/true"], "read_files": [".env"], "result": "exit_only"}
    (tmp_path / ".env").write_text("sentinel")
    with patch.object(host.subprocess, "run") as run:
        assert not host.cli(["/usr/bin/true", "extra"], [rule], tmp_path)["executed"]
        with pytest.raises(ValueError):
            host.cli(rule["argv"], [rule], tmp_path)
        run.assert_not_called()


def test_policy_integrity_and_mcp(tmp_path):
    policy = tmp_path / "policy"
    policy.write_text('{"grants":[]}')
    policy.chmod(0o600)
    args = [sys.executable, "-I", "-B", str(script), str(policy), hashlib.sha256(policy.read_bytes()).hexdigest()]
    request = {"id": 1, "method": "tools/call", "params": {"name": "host_cli", "arguments": {"argv": ["/usr/bin/true"]}}}
    p = subprocess.run(args, input=json.dumps(request) + "\n", text=True, capture_output=True, check=True)
    assert json.loads(p.stdout)["result"]["isError"]
    policy.write_text('{"grants":[{}]}')
    assert subprocess.run(args, input="", text=True, capture_output=True, check=False).returncode != 0


def test_one_use_owner_signature(tmp_path):
    auth = importlib.util.spec_from_file_location("approve", script.with_name("approve_worker.py"))
    signer = importlib.util.module_from_spec(auth)
    auth.loader.exec_module(signer)
    key = tmp_path / "owner"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    pub = key.with_suffix(".pub").read_text().strip()
    args = ["/usr/bin/true"]
    data = signer.issue(key, "expert", args, [], [])
    path = tmp_path / "test.grant"
    path.write_text(data.replace("true", "false"))
    assert host.consume(tmp_path, "expert", ["/usr/bin/false"], pub) is None
    path.write_text(data)
    assert host.consume(tmp_path, "coder", args, pub) is None
    assert host.consume(tmp_path, "expert", args + ["--extra"], pub) is None
    assert host.consume(tmp_path, "expert", args, pub)["result"] == "exit_only"
    path.write_text(data)
    assert host.consume(tmp_path, "expert", args, pub) is None


@pytest.mark.skipif(sys.platform != "linux" or host.platform.machine() != "x86_64", reason="Linux Landlock host")
def test_kernel_and_exact_command(tmp_path):
    args = ["/usr/bin/true"]
    rule = {"argv": args, "read_files": [], "result": "exit_only"}
    assert host.cli(args, [rule], tmp_path) == {"executed": True, "exit_code": 0}
    secret = tmp_path / ".env"
    secret.write_text("synthetic-marker")
    check = ["/usr/bin/cat", str(secret)]  # Opening the file exercises Landlock, access(2) does not.
    assert host.cli(check, [dict(rule, argv=check)], tmp_path)["exit_code"] != 0


def test_expired_signature(tmp_path):
    import time

    auth = importlib.util.spec_from_file_location("approve", script.with_name("approve_worker.py"))
    signer = importlib.util.module_from_spec(auth)
    auth.loader.exec_module(signer)
    key = tmp_path / "owner"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    argv = ["/usr/bin/true"]
    with patch.object(signer.time, "time", return_value=time.time() - 800):
        packet = signer.issue(key, "expert", argv, [], [])
    (tmp_path / "expired.grant").write_text(packet)
    assert host.consume(tmp_path, "expert", argv, key.with_suffix(".pub").read_text().strip()) is None


def test_chat_batch(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    module = importlib.util.spec_from_file_location(
        "approval", script.parents[1] / "adapters/worker_approval/__init__.py")
    approval = importlib.util.module_from_spec(module)
    module.loader.exec_module(approval)
    monkeypatch.setitem(sys.modules, "gateway.owner_identity", SimpleNamespace(host_owner_subject=lambda: "owner"))
    home = tmp_path / ".hermes"
    directory = home / "credentials/worker-approvals/expert"
    directory.mkdir(parents=True)
    (home / "gateway.pid").write_text(json.dumps({"pid": os.getpid()}))
    config = {"worker": "expert", "chat_rules": json.loads(script.with_name("chat_rules.example.json").read_text())}
    argv = ["/usr/bin/gh", "pr", "merge", "7", "--repo", "ee-/hermes3", "--merge", "--match-head-commit", "a"*40]
    other = [*argv[:3], "8", *argv[4:]]
    with pytest.raises(ValueError):
        host.plan(tmp_path, config, [argv + ["--admin"]])
    source = SimpleNamespace(user_id="main", platform=SimpleNamespace(value="local"), chat_type="dm")
    ctx = SimpleNamespace(ask_choice=lambda question, labels: None)
    def confirm(ticket):
        return approval.approve(ticket, ctx, home, source, "session")
    ticket = host.plan(tmp_path, config, [argv])["ticket"]
    assert "所有者" in confirm(ticket)
    source.user_id = "owner"
    assert "未批准" in confirm(ticket)
    assert "已处理" in confirm(ticket)
    ticket = host.plan(tmp_path, config, [argv])["ticket"]
    with patch.object(host.time, "time", return_value=host.time.time()+700):
        assert "过期" in confirm(ticket)
    if not sys.platform.startswith("linux"):
        return
    ticket = host.plan(tmp_path, config, [argv, other])["ticket"]
    ctx.ask_choice = lambda question, labels: labels[1] if json.dumps(argv) in question else None
    with patch.object(host.subprocess, "run") as run:
        assert "已批准" in confirm(ticket)
        with pytest.raises(ValueError):
            host.redeem(tmp_path, dict(config, worker="coder"), argv, ticket)
        with pytest.raises(ValueError):
            host.redeem(tmp_path, config, [*argv[:-1], "b"*40], ticket)
        assert host.redeem(tmp_path, config, argv, ticket)["argv"] == argv
        with pytest.raises(ValueError):
            host.redeem(tmp_path, config, argv, ticket)
        assert host.redeem(tmp_path, config, other, ticket)["argv"] == other
        run.assert_not_called()
