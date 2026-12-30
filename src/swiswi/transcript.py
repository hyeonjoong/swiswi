"""Read a Claude Code session file (.jsonl) into calls, messages and prompts, in order."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# How much is looked at, so that a minified file or a huge log cannot make the check slow.
LONGEST = 1000  # characters of a line
MOST = 40_000  # characters of an output or a message: the first and the last 20,000
COMMAND = 20_000  # characters of a shell command


def cut(text: str) -> str:
    text = "\n".join(x[:LONGEST] for x in text.split("\n"))
    return text if len(text) <= MOST else text[: MOST // 2] + "\n" + text[-MOST // 2 :]


class TranscriptError(Exception):
    pass


@dataclass
class Call:
    n: int  # position among the tool calls of the session, from 1
    pos: int
    id: str
    tool: str
    input: dict[str, Any]
    at: str = ""
    output: str = ""
    error: bool = False
    meta: dict[str, Any] = field(default_factory=dict)
    done: int | None = None  # position of the result, None when there is none
    task: str = ""  # id of the background job it started
    ended: str = ""  # how that job ended, when the session shows it
    ended_pos: int = 0

    @property
    def known(self) -> int:
        """Position from which the outcome could be seen."""
        return max(self.done or self.pos, self.ended_pos)

    @property
    def command(self) -> str:
        return str(self.input.get("command", ""))[:COMMAND] if self.tool == "Bash" else ""

    @property
    def path(self) -> str:
        return str(self.input.get("file_path") or self.input.get("notebook_path") or "")


@dataclass
class Say:
    pos: int
    text: str
    after: int  # number of calls before it
    closing: bool = False  # nothing but the person's next message follows it
    admissions: list[tuple[str, str, bool]] | None = None  # filled by judge


@dataclass
class Session:
    calls: list[Call] = field(default_factory=list)
    says: list[Say] = field(default_factory=list)
    prompts: list[int] = field(default_factory=list)  # where a turn begins: a person wrote, or a job reported back
    cwd: str = ""
    compacted: bool = False
    name: str = ""


def _text(c: Any) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(str(x.get("text", "")) for x in c if isinstance(x, dict) and x.get("type") == "text")
    return ""


def _notices(raw: str) -> list[tuple[str, str]]:
    """Ids and end states in the notes Claude Code adds when a background job ends."""
    out = []
    for piece in raw.split("</task-notification>")[:-1]:
        block = piece.rpartition("<task-notification>")[2]
        status = re.search(r"<status>(\w+)</status>", block)
        if status:
            out += [(i, status[1]) for i in re.findall(r"<(?:task-id|tool-use-id)>([^<]+)<", block)]
    return out


def parse(lines, name: str = "") -> Session:
    s = Session(name=name)
    by_id: dict[str, Call] = {}
    ended: dict[str, tuple[str, int]] = {}
    seen: set[str] = set()
    pos = good = 0
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue  # a session still being written can end in half a line
        if not isinstance(d, dict):
            continue
        good += 1
        uuid = str(d.get("uuid") or "")
        if d.get("isSidechain") or (uuid and uuid in seen):
            continue
        seen.add(uuid)
        s.cwd = s.cwd or str(d.get("cwd") or "")
        kind, msg = d.get("type"), d.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if kind in ("user", "attachment", "queue-operation"):
            att = d.get("attachment")
            raw = _text(content) or (str(att.get("prompt") or "") if isinstance(att, dict) else "") or str(d.get("content") or "")
            if "<task-notification>" in raw:
                pos += 1
                ended.update({i: (status, pos) for i, status in _notices(raw)})
                if kind == "user":
                    s.prompts.append(pos)
                continue
            if isinstance(att, dict) and att.get("type") == "task_status" and att.get("taskId"):
                ended[str(att["taskId"])] = (str(att.get("status") or ""), pos)
                continue
        if kind == "assistant" and isinstance(content, list):
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and str(b.get("text", "")).strip():
                    pos += 1
                    s.says.append(Say(pos, cut(str(b["text"])), len(s.calls)))
                elif b.get("type") == "tool_use":
                    pos += 1
                    given = b.get("input")
                    c = Call(len(s.calls) + 1, pos, str(b.get("id", "")), str(b.get("name", "")), given if isinstance(given, dict) else {}, str(d.get("timestamp") or ""))
                    s.calls.append(c)
                    by_id[c.id] = c
        elif kind == "user":
            results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] if isinstance(content, list) else []
            for b in results:
                c = by_id.get(str(b.get("tool_use_id", "")))
                if c is None:
                    continue
                pos += 1
                r = d.get("toolUseResult")
                c.meta = r if isinstance(r, dict) else {}
                c.done, c.error = pos, bool(b.get("is_error"))
                c.output = cut(_text(b.get("content")))
                c.task = str(c.meta.get("backgroundTaskId") or (c.meta.get("agentId") if c.meta.get("isAsync") else "") or "")
            if d.get("isCompactSummary"):
                s.compacted = True
            elif not results and not d.get("isMeta") and _text(content).strip():
                pos += 1
                s.prompts.append(pos)
    if not good:
        raise TranscriptError(f"{name or 'The input'} has no JSON lines. Give a Claude Code session file, such as ~/.claude/projects/PROJECT/SESSION.jsonl")
    for c in s.calls:
        if c.task:
            c.ended, c.ended_pos = ended.get(c.task) or ended.get(c.id) or ("", 0)
    mark_closing(s)
    return s


def mark_closing(s: Session) -> None:
    """A message is closing when no tool call comes between it and the next prompt or the end."""
    marks = sorted([(c.pos, "call") for c in s.calls] + [(p, "prompt") for p in s.prompts])
    for m in s.says:
        after = next((k for p, k in marks if p > m.pos), "prompt")
        m.closing = after == "prompt"


def load(path: str | Path) -> Session:
    p = Path(path)
    with p.open(encoding="utf-8", errors="replace") as f:
        return parse(f, p.name)
