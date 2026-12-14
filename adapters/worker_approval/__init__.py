"""Chat-only approval. The gateway never executes worker commands."""
import json
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path


def serve(listener, commands, expires):
    with listener:
        while commands and time.time() < expires:
            listener.settimeout(max(.01, expires - time.time()))
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                return
            with conn:
                try:
                    conn.settimeout(2)
                    _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        continue
                    argv = json.loads(conn.recv(8192))
                    if time.time() < expires and argv in commands:
                        commands.remove(argv)
                        conn.sendall(b"once")
                    else:
                        conn.sendall(b"denied")
                except (ValueError, OSError):
                    continue


def approve(raw, ctx, home, source, session_id):
    from gateway.owner_identity import host_owner_subject

    if (not session_id or getattr(source, "user_id", None) != host_owner_subject()
            or getattr(source, "chat_type", None) != "dm"
            or getattr(getattr(source, "platform", None), "value", None) != "local"):
        return "请在本机所有者的 Hermes 私聊中确认。"
    if json.loads((home / "gateway.pid").read_text())["pid"] != os.getpid():
        return "需要使用在线 Hermes 网关。"
    ticket = raw.strip()
    if not re.fullmatch(r"(coder|expert)-[a-f0-9]{32}", ticket):
        return "用法 /worker-approve <请求编号>"
    worker = ticket.split("-")[0]
    path = home / "credentials/worker-approvals" / worker / (ticket + ".pending")
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 8192:
        return "请求不存在或已处理。"
    request = json.loads(path.read_bytes())
    commands = request["commands"]
    if not 0 < request["expires"] - time.time() <= 600:
        return "请求已过期。"
    if not isinstance(commands, list) or not commands or len(commands) > 10:
        return "请求格式无效。"
    if not all(isinstance(cmd, list) and 2 <= len(cmd) <= 64 and all(
            isinstance(arg, str) and re.fullmatch(r"[A-Za-z0-9_./,:=@+-]{1,256}", arg)
            for arg in cmd) for cmd in commands):
        return "请求格式无效。"
    display = "\n".join(json.dumps(cmd, ensure_ascii=True) for cmd in commands)
    if len(display) > 1600:
        return "命令太长，无法完整显示。"
    # A ticket can be reviewed only once, even across profiles and concurrent viewers.
    try:
        path.unlink()
    except FileNotFoundError:
        return "请求已处理。"
    question = (f"允许 {worker} 用宿主登录执行以下命令？每条仅一次，10 分钟有效。"
                "请逐条核对仓库、操作和参数。\n" + display)
    if ctx.ask_choice(question, ["拒绝", "批准这批命令"]) != "批准这批命令":
        return "未批准。"
    if time.time() >= request["expires"]:
        return "请求已过期。"
    with_listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        with_listener.bind("\0hermes-worker-" + ticket)
        with_listener.listen(4)
        threading.Thread(target=serve, args=(with_listener, commands, time.time() + 600), daemon=True).start()
    except Exception:
        with_listener.close()
        raise
    return f"已批准 {worker} 的 {len(commands)} 条命令。请回到原会话让它继续，编号 {ticket}。"


def register(ctx):
    def handle(raw_args, *, source=None, session_id="", **kwargs):
        try:
            return approve(raw_args, ctx, Path.home() / ".hermes", source, session_id)
        except (KeyError, ValueError, TypeError, OSError):
            return "请求无效或审批通道不可用，未批准。"
    ctx.register_command("worker-approve", handle, description="核对并批准 worker 的一批命令",
                         args_hint="<ticket>")
