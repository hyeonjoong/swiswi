"""The Stop hook for Claude Code: hand the list back once so that the agent corrects its report."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .judge import Finding, judge
from .transcript import Say, TranscriptError, cut, load, mark_closing

MAX_ITEMS = 6
TIME_LIMIT = 8  # seconds for one check, well below the 20 that the settings give the hook


def line(x: Finding) -> str:
    if x.kind == "claim":
        return f'After step {x.step} you wrote: "{x.what}" {x.why}'
    return f"Step {x.step}, {x.kind}: {x.what}" + (f" -- {x.evidence}" if x.evidence else "")


def handle(d: dict) -> dict:
    # Without a plain "false" it cannot be ruled out that the agent was just sent back, so it may stop.
    if d.get("hook_event_name") != "Stop" or d.get("stop_hook_active") is not False:
        return {}
    path = d.get("transcript_path")
    if not path or not Path(path).exists():
        return {}
    s = load(path)
    # The file can lag behind, so the final message comes from the event itself.
    final = cut(str(d.get("last_assistant_message") or "")).strip()
    if final and (not s.says or s.says[-1].text.strip() != final):
        end = max([m.pos for m in s.says] + [c.done or c.pos for c in s.calls] + s.prompts + [0])
        s.says.append(Say(end + 1, final, len(s.calls)))
        mark_closing(s)
    running = {str(t.get("id")) for t in d.get("background_tasks") or [] if isinstance(t, dict)}
    # Only this turn: older failures were handed back when they were new.
    found = judge(s, since=s.prompts[-1] if s.prompts else 0, running=running).findings
    if not found:
        return {}
    rows = [f"{i}. {line(x)}" for i, x in enumerate(found[:MAX_ITEMS], 1)]
    if len(found) > MAX_ITEMS:
        rows.append(f"and {len(found) - MAX_ITEMS} more")
    reason = (
        "swiswi compared the tool results of this turn with your messages. These did not succeed or have no support, and the person has not been told:\n"
        + "\n".join(rows)
        + "\nWrite your closing message again so that the person can see what did not work and what that means for the result. "
        "A quick re-run is fine if it settles an item. Do not call anything done that you have not seen succeed. If an item does not matter, say so in a few words."
    )
    return {"decision": "block", "reason": reason}


def answer() -> None:
    """Read the event and print the answer."""
    d = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    out = handle(d if isinstance(d, dict) else {})
    if out:
        sys.stdout.buffer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8", "replace"))


def hook() -> int:
    """Never keeps the agent from stopping because of its own trouble.

    The check runs in a second process, which can be ended on every system even in the middle of a slow search.
    """
    trouble = ""
    try:
        # -P keeps Python from importing files of the project the hook runs in.
        run = [sys.executable, "-P", "-c", "from swiswi.claude_code import answer; answer()"]
        r = subprocess.run(run, input=sys.stdin.buffer.read(), capture_output=True, timeout=TIME_LIMIT)
        if r.returncode == 0:
            sys.stdout.buffer.write(r.stdout)
            sys.stdout.buffer.flush()
        else:
            trouble = (r.stderr.decode("utf-8", "replace").strip().splitlines() or ["unknown error"])[-1]
    except subprocess.TimeoutExpired:
        trouble = f"no answer within {TIME_LIMIT} seconds"
    except Exception as e:
        trouble = f"{type(e).__name__}: {e}"
    if trouble:  # with exit code 0 Claude Code shows this in its debug log only
        print(f"swiswi hook failed: {trouble}", file=sys.stderr)
    return 0


def default_command() -> str:
    found = shutil.which("swiswi")
    # -P keeps Python from importing files of the project the hook runs in, such as a planted json.py.
    return f'"{found}" hook' if found else f'"{sys.executable}" -P -m swiswi hook'


def settings(command: str) -> dict:
    return {"Stop": [{"hooks": [{"type": "command", "command": command, "timeout": 20}]}]}


def connect(file: Path, command: str | None = None) -> bool:
    """Add the hook to a settings file. Returns False when it was already there. Keeps a copy of the old file."""
    try:
        old = file.read_text(encoding="utf-8") if file.exists() else ""
        data = json.loads(old) if old.strip() else {}
        hooks = data.setdefault("hooks", {})
        have = hooks.setdefault("Stop", [])
        if not isinstance(have, list):
            raise ValueError("hooks.Stop is not a list")
    except (ValueError, AttributeError) as e:
        raise TranscriptError(f"{file} was not changed because it cannot be read: {e}") from e
    if re.search(r"swiswi[^,{}]* hook\b", json.dumps(have)):
        return False
    have += settings(command or default_command())["Stop"]
    file.parent.mkdir(parents=True, exist_ok=True)
    if old:
        copy, n = file.with_name(file.name + ".before-swiswi"), 1
        while copy.exists():
            n += 1
            copy = file.with_name(f"{file.name}.before-swiswi-{n}")
        copy.write_text(old, encoding="utf-8")
    file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True
