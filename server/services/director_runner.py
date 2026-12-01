"""Run a text-only Codex turn with the director's dedicated ChatGPT grant."""

import contextlib
import json
import os
import pwd
import shutil
import signal
import subprocess
import tempfile
import threading

from server.services import director_grant
from server.services.director_skill import READ, DirectorSkill

INSTRUCTIONS = (
    "你是拆书工作台的分镜导演。依据用户提交的素材生成可执行的导演提示词。"
    "保留镜头编号、人物状态、关键台词、空间关系和动作连续性。"
    "区分原作依据和创作建议，缺失依据时明确标记。只返回文本，不执行命令。"
)


def instructions(skill):
    return (
        "当前任务采用以下 SKILL.md。依照入口的条件分支，用 read_director_rule 按需读取引用文件。"
        "文件路径相对于包根目录；阅读嵌套文件中的引用时，请结合该文件所在目录解析。"
        "宿主仅支持读取规则和回复文本；涉及脚本、文件写入或外部媒体的步骤，不能宣称已经执行。"
        "\n\n" + INSTRUCTIONS + "\n\n" + skill.entry + "\n\n可读文件目录：\n" + "\n".join(sorted(skill.files))
    )


def conversation(process, folder, prompt, skill):
    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def receive():
        while True:
            line = process.stdout.readline(2_000_000)
            if not line or not line.endswith("\n"):
                raise RuntimeError("Codex 连接中断，请检查授权后重试。")
            message = json.loads(line)
            if message.get("method") != "item/tool/call":
                return message
            send({"id": message["id"], "result": skill.tool_result(message["params"])})

    def request(seq, method, params):
        send({"id": seq, "method": method, "params": params})
        while True:
            msg = receive()
            if msg.get("id") == seq:
                if "error" in msg:
                    raise RuntimeError("Codex 未接受任务，请检查模型和套餐授权。")
                return msg["result"]

    request(
        1,
        "initialize",
        {
            "capabilities": {"experimentalApi": True},
            "clientInfo": {"name": "chaishu_director", "title": director_grant.NAME, "version": "1.0"},
        },
    )
    send({"method": "initialized"})
    result = request(
        2,
        "thread/start",
        {
            "cwd": folder,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "ephemeral": True,
            "baseInstructions": instructions(skill),
            "dynamicTools": [READ],
        },
    )
    request(3, "turn/start", {"threadId": result["thread"]["id"], "input": [{"type": "text", "text": prompt}]})
    answers = []
    while True:
        msg = receive()
        params = msg.get("params", {})
        if msg.get("method") == "item/completed":
            item = params["item"]
            if item["type"] == "agentMessage" and item.get("phase") != "commentary":
                answers.append(item["text"])
        if msg.get("method") == "turn/completed":
            if params["turn"]["status"] != "completed" or not any(answers):
                raise RuntimeError("Codex 未完成生成，请检查 ChatGPT 套餐用量及模型权限。")
            return "\n\n".join(answers)


def run(prompt, turn_id):
    skill = DirectorSkill(turn_id)
    token = director_grant.access()
    binary = shutil.which("codex") or "/usr/local/bin/codex"
    with tempfile.TemporaryDirectory(prefix="chaishu-director-") as tmp:
        kwargs = {}
        if os.geteuid() == 0:
            owner = pwd.getpwnam("nobody")
            os.chown(tmp, owner.pw_uid, owner.pw_gid)
            kwargs.update(user=owner.pw_uid, group=owner.pw_gid, extra_groups=[])
        args = [binary, "app-server", "--listen", "stdio://"]
        for setting in [
            'model_provider="director"',
            'model_providers.director.name="ChatGPT plan"',
            'model_providers.director.base_url="https://api.openai.com/v1"',
            'model_providers.director.env_key="ACCESS_TOKEN"',
            'model_providers.director.wire_api="responses"',
            "model_providers.director.requires_openai_auth=false",
            "model_providers.director.supports_websockets=false",
            "features.shell_tool=false",
            "features.unified_exec=false",
            'web_search="disabled"',
        ]:
            args += ["-c", setting]
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": tmp, "CODEX_HOME": tmp, "ACCESS_TOKEN": token}
        with subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=tmp,
            env=env,
            start_new_session=True,
            **kwargs,
        ) as proc:

            def stop():
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)

            timer = threading.Timer(600, stop)
            timer.start()
            try:
                return conversation(proc, tmp, prompt, skill)
            finally:
                timer.cancel()
                stop()
