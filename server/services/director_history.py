"""Durable director conversations keyed by the project and stable scene ID."""

import json
import sqlite3
import uuid
from contextlib import contextmanager

from server.services import director_grant

INSTANCE = uuid.uuid4().hex


@contextmanager
def database():
    director_grant.ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(director_grant.ROOT / "conversations.sqlite3", timeout=10)
    db.execute("PRAGMA foreign_keys=ON")
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS turns (
                id INTEGER PRIMARY KEY, project TEXT NOT NULL, scene TEXT NOT NULL,
                prompt TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
                instance TEXT NOT NULL, material TEXT NOT NULL DEFAULT '')""")
            db.execute("""CREATE TABLE IF NOT EXISTS turn_engines (
                turn_id INTEGER PRIMARY KEY REFERENCES turns(id) ON DELETE CASCADE,
                engine TEXT NOT NULL CHECK(engine IN ('codex','grok')))""")
            db.execute("CREATE INDEX IF NOT EXISTS turns_scene ON turns(project,scene,id)")
            db.execute("""CREATE TABLE IF NOT EXISTS rule_reads (
                id INTEGER PRIMARY KEY, turn_id INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
                path TEXT NOT NULL, source TEXT NOT NULL, success INTEGER NOT NULL, reason TEXT NOT NULL,
                read_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')))""")
            db.execute("CREATE INDEX IF NOT EXISTS rule_reads_turn ON rule_reads(turn_id,id)")
            db.execute(
                """UPDATE turns SET status='failed', answer='服务重启，上一条消息未完成。'
                          WHERE status='running' AND instance<>?""",
                (INSTANCE,),
            )
            yield db
    finally:
        db.close()


def turns(db, project, scene):
    return db.execute(
        """SELECT id,prompt,answer,status,coalesce(e.engine,'codex') AS engine
                         FROM turns LEFT JOIN turn_engines e ON turns.id=e.turn_id
                         WHERE project=? AND scene=? ORDER BY id""",
        (project, scene),
    ).fetchall()


def record_read(turn_id, path, source, success, reason=""):
    with database() as db:
        db.execute(
            "INSERT INTO rule_reads(turn_id,path,source,success,reason) VALUES (?,?,?,?,?)",
            (turn_id, path, source, success, reason),
        )


def conversation_turns(db, project, scene):
    result = {row["id"]: dict(row, reads=[]) for row in turns(db, project, scene)}
    events = db.execute(
        """SELECT r.* FROM rule_reads r JOIN turns t ON t.id=r.turn_id
                           WHERE t.project=? AND t.scene=? ORDER BY r.id""",
        (project, scene),
    )
    for event in events:
        result[event["turn_id"]]["reads"].append(dict(event, success=bool(event["success"])))
    return list(result.values())


def build_input(material, previous, message):
    completed = [
        {"user": row["prompt"], "assistant": row["answer"]} for row in previous if row["status"] == "completed"
    ]
    return "继续同一场景的导演对话。按最新回复处理已确认事项。\n" + json.dumps(
        {"当前场镜素材": material, "已完成的历史对话": completed, "当前用户消息": message}, ensure_ascii=False
    )
