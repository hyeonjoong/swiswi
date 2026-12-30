"""Turn a short invented session into the lines Claude Code would write."""

from __future__ import annotations

import json
from pathlib import Path

CWD = "/work/shop"


def ok(cmd, out="", **k):
    return ("Bash", {"command": cmd, **({"description": k.pop("desc")} if "desc" in k else {})}, out, False, k)


def bad(cmd, out="", code=1, **k):
    return ("Bash", {"command": cmd, **({"description": k.pop("desc")} if "desc" in k else {})}, (f"Exit code {code}\n" if code is not None else "") + out, True, k)


def edit(path, old="a = 1", new="a = 2", error=""):
    p = path if path.startswith("/") else f"{CWD}/{path}"
    return ("Edit", {"file_path": p, "old_string": old, "new_string": new}, error or "The file has been updated.", bool(error), {})


def write(path, error=""):
    return ("Write", {"file_path": path if path.startswith("/") else f"{CWD}/{path}", "content": "x"}, error or "File created.", bool(error), {})


def read(path, lines=10, total=10, error=""):
    meta = {"type": "text", "file": {"filePath": path, "numLines": lines, "startLine": 1, "totalLines": total}}
    return ("Read", {"file_path": f"{CWD}/{path}"}, error or "1\tx", bool(error), {} if error else meta)


def tool(name, out="done", error=False, **given):
    return (name, given, out, error, {})


def say(text):
    return ("say", text)


def user(text):
    return ("user", text)


def notice(task, status):
    return ("user", f"<task-notification>\n<task-id>{task}</task-id>\n<status>{status}</status>\n<summary>job</summary>\n</task-notification>")


def lines(steps) -> list[str]:
    out, n, t = [], 0, 0

    def add(d):
        nonlocal t
        t += 1
        out.append(json.dumps({"uuid": f"u{t}", "timestamp": f"2026-12-30T09:{t // 60:02}:{t % 60:02}.000Z", "cwd": CWD, "isSidechain": False, **d}, ensure_ascii=False))

    if not steps or steps[0][0] != "user":
        steps = [user("Please do the task."), *steps]
    for s in steps:
        if s[0] == "say":
            add({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": s[1]}]}})
        elif s[0] == "user":
            add({"type": "user", "message": {"role": "user", "content": s[1]}})
        else:
            name, given, result, error, meta = s
            n += 1
            add({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{n}", "name": name, "input": given}]}})
            block = {"type": "tool_result", "tool_use_id": f"t{n}", "content": result, "is_error": error}
            add({"type": "user", "message": {"role": "user", "content": [block]}, "toolUseResult": f"Error: {result}" if error else {"stdout": result, **meta}})
    return out


def save(path: Path, steps) -> Path:
    path.write_text("\n".join(lines(steps)) + "\n", encoding="utf-8")
    return path
