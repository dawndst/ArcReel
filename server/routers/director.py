"""Single-owner director tasks, accessible only with an interactive workbench login."""

import os
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from server.auth import is_auth_enabled, oauth2_scheme_optional, verify_token
from server.services import director_grant, director_grok, director_history, director_runner


def owner(token: Annotated[str | None, Depends(oauth2_scheme_optional)] = None):
    payload = verify_token(token) if token and is_auth_enabled() else None
    if not payload or payload.get("sub") != os.environ.get("AUTH_USERNAME", "admin"):
        raise HTTPException(401, "请使用工作台账号登录")


router = APIRouter(prefix="/director", dependencies=[Depends(owner)])


class Task(BaseModel):
    prompt: str = Field(min_length=1)
    project: str = ""
    scene: str = ""
    material: str = ""
    after: int | None = None
    engine: Literal["codex", "grok"] = "codex"


@router.get("")
def status(project: str = "", scene: str = ""):
    with director_history.database() as db:
        rows = director_history.conversation_turns(db, project, scene)
        busy = db.execute("SELECT 1 FROM turns WHERE status='running' LIMIT 1").fetchone()
    return {
        "turns": rows,
        "busy": bool(busy),
        "connected": director_grant.GRANT.is_file(),
        "grok_available": director_grok.available(),
    }


def generate(turn_id, prompt, engine):
    try:
        runner = director_grok if engine == "grok" else director_runner
        answer = runner.run(prompt, turn_id)
        state = "completed"
    except RuntimeError as error:
        state, answer = "failed", str(error)
    except Exception:
        state, answer = "failed", "授权或模型服务不可用，请检查套餐授权与连接后重试。"
    with director_history.database() as db:
        db.execute("UPDATE turns SET status=?,answer=? WHERE id=? AND status='running'", (state, answer, turn_id))


@router.post("", status_code=202)
def submit(task: Task, background: BackgroundTasks):
    prompt = task.prompt.strip()
    if not prompt:
        raise HTTPException(422, "请输入制作要求或回复")
    if task.engine == "grok" and not director_grok.available():
        raise HTTPException(409, "请先在 VPS 安装并登录导演助手的 Grok CLI")
    if task.engine == "codex" and not director_grant.GRANT.is_file():
        raise HTTPException(409, "请先连接你自己的 ChatGPT 套餐")
    with director_history.database() as db:
        if db.execute("SELECT 1 FROM turns WHERE status='running' LIMIT 1").fetchone():
            raise HTTPException(409, "已有导演任务正在执行，请稍后发送")
        rows = director_history.turns(db, task.project, task.scene)
        if task.after is not None and task.after != (rows[-1]["id"] if rows else 0):
            raise HTTPException(409, "当前对话已有新消息，请核对后再发送")
        last = db.execute(
            """SELECT material FROM turns WHERE project=? AND scene=? AND material<>''
                            ORDER BY id DESC LIMIT 1""",
            (task.project, task.scene),
        ).fetchone()
        old_material = last["material"] if last else ""
        material = task.material or old_material
        context = director_history.build_input(material, rows, prompt)
        new_material = material if material != old_material else ""
        turn_id = db.execute(
            """INSERT INTO turns(project,scene,prompt,status,instance,material)
                               VALUES (?,?,?,'running',?,?)""",
            (task.project, task.scene, prompt, director_history.INSTANCE, new_material),
        ).lastrowid
        db.execute("INSERT INTO turn_engines(turn_id,engine) VALUES (?,?)", (turn_id, task.engine))
    background.add_task(generate, turn_id, context, task.engine)
    return {"id": turn_id}
