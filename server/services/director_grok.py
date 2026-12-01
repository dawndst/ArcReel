"""Grok ACP runner with a per-turn, loopback-only rule-reading MCP service."""

import json
import logging
import os
import pwd
import re
import secrets
import signal
import subprocess
import tempfile
import threading
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from server.services.director_runner import instructions
from server.services.director_skill import READ, DirectorSkill

BINARY = Path("/usr/local/libexec/chaishu-director/grok")
AUTH = Path.home() / ".grok/auth.json"
USER = "chaishu-grok"


def available():
    return os.access(BINARY, os.X_OK) and AUTH.is_file()


def session_credentials():
    # The owner's CLI owns refresh-token rotation. Give the worker only the short-lived session.
    def load():
        return {
            k: {field: value for field, value in v.items() if field != "refresh_token"}
            for k, v in json.loads(AUTH.read_text()).items()
            if isinstance(v, dict) and v.get("key")
        }

    def valid(records):
        return bool(records) and all(
            (datetime.fromisoformat(v["expires_at"].replace("Z", "+00:00")) - datetime.now(UTC)).total_seconds() > 660
            for v in records.values()
        )

    records = load()
    if not valid(records):
        subprocess.run(
            [str(BINARY), "--no-auto-update", "models"],
            cwd=tempfile.gettempdir(),
            env={"HOME": str(Path.home()), "PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=40,
            check=False,
        )
        records = load()
    if not valid(records):
        raise RuntimeError("Grok 登录已过期，请在 VPS 上重新运行 grok login。")
    return records


@contextmanager
def rules_endpoint(skill):
    token = secrets.token_urlsafe(32)

    class Rules(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self):
            if self.path != "/" + token:
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 65536:
                    raise ValueError
                msg = json.loads(self.rfile.read(size))
                method = msg["method"]
            except (KeyError, ValueError, TypeError):
                self.send_error(400)
                return
            if "id" not in msg:
                self.send_response(202)
                self.end_headers()
                return
            params = msg.get("params", {})
            reply = {"jsonrpc": "2.0", "id": msg["id"]}
            if method == "initialize":
                result = {
                    "protocolVersion": params.get("protocolVersion", "2025-03-26"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "director", "version": "1"},
                }
            elif method == "tools/list":
                result = {"tools": [{k: READ[k] for k in ("name", "description", "inputSchema")}]}
            elif method == "tools/call":
                out = skill.tool_result({"tool": params.get("name"), "arguments": params.get("arguments")})
                result = {
                    "isError": not out["success"],
                    "content": [{"type": "text", "text": out["contentItems"][0]["text"]}],
                }
            elif method == "ping":
                result = {}
            else:
                result = None
                reply["error"] = {"code": -32601, "message": "Method not found"}
            if result is not None:
                reply["result"] = result
            body = json.dumps(reply, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Rules) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/{token}"
        finally:
            server.shutdown()
            thread.join()


def drive(proc, cwd, endpoint, prompt, turn_id=None):
    text = []
    denied_tool = None

    def send(message):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        proc.stdin.flush()

    def request(seq, method, params):
        nonlocal denied_tool
        send({"id": seq, "method": method, "params": params})
        while line := proc.stdout.readline():
            msg = json.loads(line)
            if "method" in msg and "id" in msg:
                # Only the registered read tool is pre-approved. Reject other interactive requests.
                if msg["method"] == "session/request_permission":
                    params = msg["params"]
                    call = params.get("toolCall", {})
                    raw = call.get("rawInput") or {}
                    tool = raw.get("tool_name") if isinstance(raw, dict) else None
                    if tool is None:
                        tool = call.get("title")
                    allowed = tool == "director__read_director_rule" and (
                        call.get("title") == tool
                        or (call.get("title") == "CallMcpTool" and raw.get("variant") == "UseTool")
                    )
                    kind = "allow_once" if allowed else "reject_once"
                    choice = next((o["optionId"] for o in params["options"] if o["kind"] == kind), None)
                    if not allowed or not choice:
                        name = tool if call.get("title") == "CallMcpTool" else call.get("title")
                        denied_tool = (
                            name
                            if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name)
                            else "未标识工具"
                        )
                        logging.getLogger(__name__).warning("Grok turn %s denied tool %s", turn_id, denied_tool)
                    outcome = {"outcome": "selected", "optionId": choice} if choice else {"outcome": "cancelled"}
                    send({"id": msg["id"], "result": {"outcome": outcome}})
                else:
                    send({"id": msg["id"], "error": {"code": -32601, "message": "Not supported"}})
            elif msg.get("method") == "session/update":
                update = msg["params"]["update"]
                if update.get("sessionUpdate") == "agent_message_chunk":
                    chunk = update.get("content", {})
                    if chunk.get("type") == "text":
                        text.append(chunk["text"])
            elif msg.get("id") == seq:
                if "error" in msg:
                    raise RuntimeError(f"Grok {method} 请求失败（{msg['error'].get('code')}）。")
                return msg["result"]
        raise RuntimeError("Grok 进程已退出或任务超时。")

    request(
        1,
        "initialize",
        {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "chaishu-director", "version": "1"}},
    )
    session = request(
        2,
        "session/new",
        {"cwd": cwd, "mcpServers": [{"type": "http", "name": "director", "url": endpoint, "headers": []}]},
    )
    result = request(
        3, "session/prompt", {"sessionId": session["sessionId"], "prompt": [{"type": "text", "text": prompt}]}
    )
    if (
        result.get("stopReason") == "cancelled"
        and (result.get("_meta") or {}).get("cancellationCategory") == "PermissionRejected"
    ):
        # Continue the same session once, keeping the permission decision in force.
        text.clear()
        result = request(
            4,
            "session/prompt",
            {
                "sessionId": session["sessionId"],
                "prompt": [
                    {
                        "type": "text",
                        "text": "刚才的工具权限已被拒绝，请尊重该决定。沿用本会话的场镜素材和导演要求。"
                        "规则只能通过 director 服务的 read_director_rule 读取；场镜资料已随对话提供。"
                        "如果工作所需操作不可用，请在聊天正文说明缺少什么。需要确认版本时直接用文字提问。",
                    }
                ],
            },
        )
    answer = "".join(text).strip()
    reason = result.get("stopReason")
    if reason != "end_turn":
        label = {
            "max_tokens": "回复达到输出长度上限",
            "max_turn_requests": "本轮达到请求次数上限",
            "cancelled": "本轮已中止",
            "refusal": "模型拒绝了本次请求",
        }.get(reason, "本轮提前结束")
        codes = [reason, (result.get("_meta") or {}).get("cancellationCategory")]
        detail = " / ".join(
            code for code in codes if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", code)
        )
        if (result.get("_meta") or {}).get("cancellationCategory") == "PermissionRejected":
            which = f"（{denied_tool}）" if denied_tool else "（Grok 未提供工具名）"
            raise RuntimeError(f"Grok 在当前对话续接一次后仍遇到工具权限拒绝{which}。")
        raise RuntimeError(f"Grok {label}（{detail or '未提供结束码'}）。")
    if not answer:
        raise RuntimeError("Grok 已结束本轮，但未返回可显示的回复正文（end_turn）。")
    return answer


def run(prompt, turn_id):
    owner = pwd.getpwnam(USER)
    credentials = session_credentials()
    skill = DirectorSkill(turn_id)
    with tempfile.TemporaryDirectory(prefix="chaishu-grok-") as tmp, rules_endpoint(skill) as endpoint:
        root = Path(tmp)
        home = root / ".grok"
        home.mkdir(mode=0o700)
        auth = home / "auth.json"
        auth.write_text(json.dumps(credentials))
        auth.chmod(0o600)
        for path in (root, home, auth):
            os.chown(path, owner.pw_uid, owner.pw_gid)
        args = [
            str(BINARY),
            "--no-auto-update",
            "--tools",
            "GetMcpTools,CallMcpTool",
            "--no-subagents",
            "--no-plan",
            "--disable-web-search",
            "--allow",
            "MCPTool(director__read_director_rule)",
            "--system-prompt-override",
            instructions(skill)
            + "\n当前为工作台文字对话，场镜素材已随消息提供。需要规则时调用 director 服务的 read_director_rule；无需访问本机项目、终端或其他服务。需要导演确认时直接在回复正文提问。",
            "agent",
            "stdio",
        ]
        env = {
            "HOME": tmp,
            "GROK_HOME": str(home),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "GROK_DISABLE_AUTOUPDATER": "1",
        }
        with subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=tmp,
            env=env,
            text=True,
            start_new_session=True,
            user=owner.pw_uid,
            group=owner.pw_gid,
            extra_groups=[],
        ) as proc:

            def stop():
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)

            timer = threading.Timer(600, stop)
            timer.start()
            try:
                return drive(proc, tmp, endpoint, prompt, turn_id)
            finally:
                timer.cancel()
                stop()
