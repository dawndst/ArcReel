import io
import json
from types import SimpleNamespace

import pytest

from server.services.director_grok import drive


def response(seq, **result):
    return {"id": seq, "result": result}


def stopped(seq, category):
    return response(seq, stopReason="cancelled", _meta={"cancellationCategory": category})


def reply(text):
    return {
        "method": "session/update",
        "params": {"update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}},
    }


def process(*messages):
    rows = [response(1), response(2, sessionId="original"), *messages]
    return SimpleNamespace(stdout=io.StringIO("".join(json.dumps(m) + "\n" for m in rows)), stdin=io.StringIO())


def test_denied_tool_continues_once_in_original_session():
    permission = {
        "method": "session/request_permission",
        "id": 20,
        "params": {
            "toolCall": {"title": "Shell", "rawInput": {"tool_name": "director__read_director_rule"}},
            "options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}],
        },
    }
    proc = process(
        permission,
        reply("partial"),
        stopped(3, "PermissionRejected"),
        reply("choose a version"),
        response(4, stopReason="end_turn"),
    )
    assert drive(proc, "/tmp", "endpoint", "unique original material") == "choose a version"
    messages = [json.loads(line) for line in proc.stdin.getvalue().splitlines()]
    assert messages[-2]["result"]["outcome"]["optionId"] == "no"
    assert messages[-1]["params"]["sessionId"] == "original"
    assert "unique original material" not in str(messages[-1])


def test_second_rejection_stops():
    proc = process(stopped(3, "PermissionRejected"), stopped(4, "PermissionRejected"))
    with pytest.raises(RuntimeError, match="续接一次"):
        drive(proc, "/tmp", "endpoint", "scene")


def test_other_cancellation_stays_cancelled():
    proc = process(stopped(3, "UserInterrupt"))
    with pytest.raises(RuntimeError, match="UserInterrupt"):
        drive(proc, "/tmp", "endpoint", "scene")
    assert len(proc.stdin.getvalue().splitlines()) == 3
