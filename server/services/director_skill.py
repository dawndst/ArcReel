"""Read the selected director skill from its original private installation."""

import os
from pathlib import Path

from server.services import director_history

DEFAULT_ROOT = "/var/lib/chaishu-director/skills/director-seedance-prompt"
READ = {
    "type": "function",
    "name": "read_director_rule",
    "description": "读取当前导演 SKILL 的规则文件。path 使用相对包根目录的路径。",
    "deferLoading": False,
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    },
}


class DirectorSkill:
    def __init__(self, turn_id):
        self.turn_id = turn_id
        self.root = Path(os.environ.get("CHAISHU_DIRECTOR_SKILL_DIR", DEFAULT_ROOT)).resolve()
        self.files = {
            path.relative_to(self.root).as_posix()
            for path in self.root.rglob("*")
            if path.suffix.lower() in {".md", ".yaml", ".json"}
            and path.is_file()
            and path.resolve().is_relative_to(self.root)
        }
        try:
            self.entry = self.read("SKILL.md", source="entry")
        except (OSError, ValueError) as error:
            raise RuntimeError("导演 SKILL 入口无法读取，请检查服务器安装目录。") from error

    def read(self, name, source="tool"):
        reason = ""
        try:
            if not isinstance(name, str) or name not in self.files:
                reason = "路径不在可读规则目录中"
                raise ValueError(reason)
            path = (self.root / name).resolve(strict=True)
            if not path.is_relative_to(self.root):
                reason = "路径超出规则目录"
                raise ValueError(reason)
            content = path.read_text(encoding="utf-8")
        except (OSError, ValueError) as error:
            director_history.record_read(
                self.turn_id, name if isinstance(name, str) else "", source, False, reason or type(error).__name__
            )
            raise
        director_history.record_read(self.turn_id, name, source, True)
        return content

    def tool_result(self, params):
        try:
            args = params.get("arguments")
            if params.get("tool") != READ["name"] or not isinstance(args, dict):
                raise ValueError("unknown tool")
            text = self.read(args.get("path"))
            ok = True
        except (OSError, ValueError):
            text, ok = "请按规则目录中的相对路径读取文件。", False
        return {"success": ok, "contentItems": [{"type": "inputText", "text": text}]}
