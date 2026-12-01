"""Send one native permission request and await its JSON-RPC response."""

import json
import sys
from pathlib import Path


def send(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


protocol, scenario = sys.argv[1:3]
candidate = "<<<PAPERFLOW_BODY>>>\nThe finding remained stable.\n<<<END_PAPERFLOW_BODY>>>"
permission_id = "fixture-permission"
prompt_id = None
note = Path.cwd() / "note.txt"
if scenario in {"inside", "mismatch", "duplicate"}:
    note.write_text("fixture", encoding="utf-8")
read_scope = {"fileSystem": {"entries": [
    {"access": "read", "path": {"type": "path", "path": str(note)}},
]}}
for line in sys.stdin:
    frame = json.loads(line)
    method = frame.get("method")
    rpc_id = frame.get("id")
    if method == "initialize":
        send(id=rpc_id, result={"protocolVersion": 1})
    elif method == "thread/start":
        send(id=rpc_id, result={"thread": {"id": "thread"}, "model": "fixture"})
    elif method == "session/new":
        send(id=rpc_id, result={"sessionId": "session", "models": {"currentModelId": "fixture"}})
    elif method == "turn/start":
        send(id=rpc_id, result={"turn": {"id": "turn"}})
        if scenario == "inside":
            send(id=permission_id, method="item/permissions/requestApproval", params={
                "threadId": "thread", "turnId": "turn", "permissions": read_scope,
            })
        else:
            send(id=permission_id, method="item/commandExecution/requestApproval", params={
                "threadId": "thread", "turnId": "turn", "reason": "Fixture command",
            })
    elif method == "session/prompt":
        prompt_id = rpc_id
        outside = note.parent.parent / "outside.txt"
        path = outside if scenario == "outside" else note
        send(id=permission_id, method="session/request_permission", params={
            "sessionId": "session", "toolCall": {
                "toolCallId": "tool", "name": "read", "title": "Read note", "kind": "read",
                "rawInput": {"path": note.name if scenario == "inside" else str(outside)},
                "locations": [{"path": str(path)}],
            }, "options": [
                {"kind": "allow_once", "optionId": "allow-one"},
                {"kind": "allow_always", "optionId": (
                    "allow-one" if scenario == "duplicate" else "must-not-use"
                )},
                {"kind": "reject_once", "optionId": "reject-one"},
            ],
        })
    elif rpc_id == permission_id:
        expected = (
            {"permissions": read_scope, "scope": "turn"} if protocol == "codex"
            else {"outcome": {"outcome": "selected", "optionId": "allow-one"}}
        )
        if scenario == "inside" and frame.get("result") == expected:
            if protocol == "codex":
                send(method="item/completed", params={"threadId": "thread", "item": {
                    "type": "agentMessage", "phase": "final_answer", "text": candidate,
                }})
                send(method="turn/completed", params={
                    "threadId": "thread", "turn": {"id": "turn", "status": "completed"},
                })
            else:
                send(method="session/update", params={"sessionId": "session", "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"text": candidate},
                }})
                send(id=prompt_id, result={"stopReason": "end_turn"})
        break
