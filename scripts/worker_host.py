"""Worker-owned MCP tools. Public HTTPS reads plus exact, operator-defined CLI grants."""
import ctypes
import hashlib
import ipaddress
import json
import os
import platform
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

LIMIT = 65536


def public_get(url):
    """No ambient proxy, redirects, cookies, caller-supplied headers or DNS re-resolution."""
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii() or re.search(r"[\x00-\x20\\\x7f]", url):
        raise ValueError
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.netloc.lower() != host or
            not re.fullmatch(r"[a-z0-9][a-z0-9.-]*[a-z0-9]", host) or not host[-1].isalpha() or parsed.fragment):
        raise ValueError
    ips = [ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local for ip in ips):
        raise ValueError
    cmd = ["/usr/bin/curl", "-q", "--silent", "--globoff", "--proto", "=https", "--max-time", "15",
           "--max-filesize", str(LIMIT), "--resolve", f"{host}:443:{ips[0]}",
           "--write-out", "\\n%{http_code}", "--url", url]
    result = subprocess.run(cmd, cwd="/", env={}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True, timeout=20)
    body, status = result.stdout.rsplit(b"\n", 1)
    if len(body) > LIMIT or b"\x00" in body:
        raise ValueError
    return {"status": int(status), "body": body.decode("utf-8")}


def restrict(paths):
    """Linux x86_64, Landlock ABI 3+. Fail closed before exec."""
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise RuntimeError
    libc = ctypes.CDLL(None, use_errno=True)

    def ok(n):
        if n < 0:
            raise OSError(ctypes.get_errno())
        return n

    abi = ok(libc.syscall(444, 0, 0, 1))
    if abi < 3:
        raise RuntimeError
    mask = (1 << (16 if abi >= 5 else 15)) - 1
    fd = ok(libc.syscall(444, struct.pack("Q", mask), 8, 0))
    for item in ["/usr", "/etc/ssl", "/etc/ca-certificates", "/etc/nsswitch.conf", "/etc/hosts",
                 "/etc/resolv.conf", "/etc/gai.conf", "/etc/ld.so.cache", "/run/systemd/resolve",
                 "/dev/null", "/dev/urandom", *paths]:
        path = Path(item)
        if not path.exists():
            if item in paths:
                raise ValueError
            continue
        handle = os.open(path, os.O_PATH)
        rights = 4  # READ_FILE
        if path.is_dir():
            rights |= 8  # READ_DIR
        if item == "/usr":
            rights |= 1  # EXECUTE
        if item == "/dev/null":
            rights |= 2
        ok(libc.syscall(445, fd, 1, struct.pack("Qi", rights, handle), 0))
        os.close(handle)
    ok(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
    ok(libc.syscall(446, fd, 0))
    os.close(fd)


def consume(directory, worker, argv, public_key):
    """Verify the owner signature, match exact arguments, atomically consume before execution."""
    for packet in directory.glob("*.grant"):
        try:
            if packet.is_symlink() or packet.stat().st_size > 32768:
                continue
            obj = json.loads(packet.read_bytes())
            data = obj["data"]
            claim = json.loads(data)
            if claim["worker"] != worker or claim["argv"] != argv:
                continue
            if not time.time() < claim["expires"] <= time.time() + 630:
                continue
            nonce = claim["nonce"]
            if not re.fullmatch("[0-9a-f]{32}", nonce):
                continue
            with tempfile.TemporaryDirectory() as tmp:
                sig, allowed = Path(tmp) / "sig", Path(tmp) / "allowed"
                sig.write_text(obj["signature"])
                allowed.write_text("owner " + public_key + "\n")
                r = subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", "owner",
                                    "-n", "hermes-worker-v1", "-s", str(sig)], input=data.encode(),
                                   env={"PATH": "/usr/bin:/bin"}, cwd="/", capture_output=True, timeout=5, check=False)
                if r.returncode:
                    continue
            (directory / (nonce + ".used")).touch(mode=0o600, exist_ok=False)
            packet.unlink()
            return claim
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            continue
    return None


def cli(argv, grants, home, approve=None):
    if not isinstance(argv, list) or not 1 <= len(argv) <= 64 or not all(
        isinstance(s, str) and s.isprintable() and len(s) <= 1024 for s in argv
    ):
        raise ValueError
    rule = next((g for g in grants if g["argv"] == argv), None)
    if rule is None and approve:
        rule = approve(argv)
    if rule is None:
        return {"executed": False, "reason": "No exact owner grant. Stop and ask the owner. Do not delegate."}
    exe = Path(argv[0])
    if not exe.is_absolute() or not exe.resolve().is_relative_to("/usr/bin") or exe.stat().st_uid != 0:
        raise ValueError
    files = []
    for name in rule["read_files"]:
        p = (home / name).resolve(strict=True)
        if not p.is_relative_to(home / ".config") or not p.is_file() or p.name.startswith(".env"):
            raise ValueError
        files.append(str(p))
    if rule.get("result") not in ("exit_only", "json_fields"):
        raise ValueError
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "NO_COLOR": "1"}
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(argv, shell=False, cwd=d, env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE if rule["result"] == "json_fields" else subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False, preexec_fn=lambda: restrict(files))
    result = {"executed": True, "exit_code": r.returncode}
    if r.returncode == 0 and rule["result"] == "json_fields":
        data = json.loads(r.stdout)
        rows = data if isinstance(data, list) else [data]
        result["rows"] = [{k: row[k] for k in rule["fields"] if type(row[k]) in (str, int, bool)}
                          for row in rows[:100]]
    return result


def plan(home, config, commands):
    import secrets

    worker = config["worker"]
    if worker not in ("coder", "expert") or not isinstance(commands, list) or not 1 <= len(commands) <= 10:
        raise ValueError
    for argv in commands:
        chat_rule(config, argv)
    if len(json.dumps(commands)) > 1500 or len({tuple(cmd) for cmd in commands}) != len(commands):
        raise ValueError
    ticket = worker + "-" + secrets.token_hex(16)
    directory = home / ".hermes/credentials/worker-approvals" / worker
    path = directory / (ticket + ".pending")
    with path.open("x") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump({"commands": commands, "expires": time.time() + 600}, stream)
    return {"ticket": ticket, "chat": "/worker-approve " + ticket, "executed": False}


def chat_rule(config, argv):
    if (not isinstance(argv, list) or not 2 <= len(argv) <= 64 or
            not all(isinstance(a, str) and re.fullmatch(r"[A-Za-z0-9_./,:=@+-]{1,256}", a) for a in argv)):
        raise ValueError
    for rule in config.get("chat_rules", []):
        if len(argv) == len(rule["pattern"]) and all(
            re.fullmatch(pattern, arg) for pattern, arg in zip(rule["pattern"], argv, strict=True)
        ):
            return {**rule, "argv": argv}
    raise ValueError


def redeem(home, config, argv, ticket):
    worker = config["worker"]
    if not isinstance(ticket, str) or not re.fullmatch(worker + r"-[a-f0-9]{32}", ticket):
        raise ValueError
    rule = chat_rule(config, argv)
    gateway = json.loads((home / ".hermes/gateway.pid").read_text())["pid"]
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
        client.settimeout(3)
        client.connect("\0hermes-worker-" + ticket)
        pid, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or pid != gateway:
            raise ValueError
        client.sendall(json.dumps(argv).encode())
        if client.recv(16) != b"once":
            raise ValueError
    return rule


def schema(name, description, key, field):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "additionalProperties": False, "properties": {key: field}, "required": [key]}}


def main():
    if not sys.flags.isolated or len(sys.argv) != 3:
        raise SystemExit("Run python -I worker_host.py /absolute/operator-policy.json SHA256")
    policy = Path(sys.argv[1])
    home = Path.home()
    os.environ.clear()
    if not policy.is_absolute() or policy.is_symlink() or policy.stat().st_uid != os.getuid():
        raise ValueError
    if not stat.S_ISREG(policy.stat().st_mode) or policy.stat().st_mode & 0o077:
        raise ValueError
    raw = policy.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sys.argv[2]:
        raise SystemExit("Policy changed. Owner review required.")
    config = json.loads(raw)
    grants = config["grants"]

    def approved(argv):
        worker = config.get("worker")
        if worker in ("expert", "coder") and config.get("public_key"):
            return consume(home / ".hermes/credentials/worker-approvals" / worker, worker, argv, config["public_key"])
        return None

    tools = [
        schema("public_get", "Read public HTTPS text or JSON directly. Never include secrets. No redirects.",
               "url", {"type": "string"}),
        schema("host_cli", "Run only an exact owner-approved argv with the host login. No shell. Owner-signed one-time approvals also accepted. For missing grants show argv to owner, never ask Main to execute. Preapproved argv: "
               + json.dumps([g["argv"] for g in grants]), "argv", {"type": "array", "items": {"type": "string"}}),
    ]
    if config.get("chat_rules"):
        tools[1]["inputSchema"]["properties"]["ticket"] = {"type": "string"}
        tools[1]["description"] = ("Use host_plan for commands needing chat approval. After owner approval "
                                   "use this with the original argv and ticket. Never delegate. Preapproved: "
                                   + json.dumps([g["argv"] for g in grants]))
        tools.append(schema("host_plan", "Request one chat approval for 1-10 exact argv lists. "
                            "Show the returned slash command to the user and stop until confirmed. "
                            "Use host_cli with that ticket for each approved command. Allowed formats: "
                            + json.dumps([r["usage"] for r in config["chat_rules"]]),
                            "commands", {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}))
    for line in sys.stdin:
        reply = {}
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict) or "id" not in msg:
                continue
            reply = {"jsonrpc": "2.0", "id": msg["id"]}
            method = msg.get("method")
            params = msg.get("params") or {}
            if method == "initialize":
                versions = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
                v = params.get("protocolVersion")
                reply["result"] = {"protocolVersion": v if v in versions else versions[0],
                                   "capabilities": {"tools": {}}, "serverInfo": {"name": "worker-host", "version": "1"}}
            elif method == "tools/list":
                reply["result"] = {"tools": tools}
            elif method == "ping":
                reply["result"] = {}
            elif method == "tools/call":
                args = params["arguments"]
                if params["name"] == "host_plan" and set(args) == {"commands"}:
                    out = plan(home, config, args["commands"])
                elif params["name"] == "host_cli" and set(args) == {"argv", "ticket"}:
                    rule = redeem(home, config, args["argv"], args["ticket"])
                    out = cli(args["argv"], [rule], home)
                elif params["name"] == "host_cli" and set(args) == {"argv"}:
                    out = cli(args["argv"], grants, home, approved)
                elif params["name"] == "public_get" and set(args) == {"url"}:
                    out = public_get(args["url"])
                else:
                    raise ValueError
                reply["result"] = {"isError": out.get("executed") is False and "ticket" not in out,
                                   "content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
            else:
                reply["error"] = {"code": -32601, "message": "Method not found"}
        except Exception:  # noqa: BLE001 - no raw CLI or host diagnostics on the wire
            reply = {"jsonrpc": "2.0", "id": reply.get("id"),
                     "error": {"code": -32603, "message": "Request failed. Check state before retrying."}}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
