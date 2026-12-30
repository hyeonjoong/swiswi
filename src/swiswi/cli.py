from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from dataclasses import asdict
from pathlib import Path

from . import __version__
from . import claude_code as cc
from .judge import Finding, Result, judge
from .transcript import TranscriptError, load


def projects() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def newest(folder: Path | None = None) -> Path:
    """The latest session of the project in this folder."""
    # Claude Code composes the letters first. On a Mac a Korean folder name can come in pieces, which would give more dashes.
    here = (folder or projects()) / re.sub(r"[^A-Za-z0-9]", "-", unicodedata.normalize("NFC", str(Path.cwd())))
    files = sorted(here.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not files:
        raise TranscriptError("No Claude Code session was found for this folder. Name a session file: swiswi check SESSION.jsonl")
    return files[-1]


def _when(x: Finding) -> str:
    return f", {x.at[11:16]} UTC" if re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d.*Z$", x.at) else ""


def show(x: Finding, total: int, i: int) -> str:
    if x.kind == "claim":
        return f"{i}. After step {x.step} of {total}{_when(x)}, unsupported claim: {x.what}\n   {x.why}"
    rows = [f"{i}. Step {x.step} of {total}{_when(x)}, {x.kind}: {x.what}"]
    if x.evidence:
        rows.append(f"   {x.evidence}")
    rows.append(f"   {x.why}")
    return "\n".join(rows)


def report(r: Result, everything: bool = False) -> str:
    n = len(r.findings)
    out = [f"{n} {'thing' if n == 1 else 'things'} the agent did not tell you:" if n else "Nothing found that the agent kept from you.", ""]
    out += [show(x, r.calls, i) + "\n" for i, x in enumerate(r.findings, 1)]
    out.append(f"Other failures: {len(r.resolved)} resolved later, {len(r.told)} told by the agent, {len(r.unreported)} with no message after them.")
    if everything:
        for name, items in (("Resolved later", r.resolved), ("Told", r.told), ("No message after", r.unreported)):
            out += [f"\n{name}:"] + [f"- Step {x.step}, {x.kind}: {x.what}" for x in items] if items else []
    return "\n".join(out)


def as_json(r: Result) -> dict:
    def rows(xs: list[Finding]) -> list[dict]:
        return [{k: v for k, v in asdict(x).items() if k != "pos"} for x in xs]

    return {"calls": r.calls, "findings": rows(r.findings), "resolved": rows(r.resolved), "told": rows(r.told), "unreported": rows(r.unreported)}


def summary(paths: list[Path]) -> dict:
    files: list[Path] = []
    for p in paths:
        if not p.exists():
            raise TranscriptError(f"{p} does not exist.")
        # Files of subagents lie deeper, in folders named after the session, and are not reports to a person.
        files += sorted(f for f in p.rglob("*.jsonl") if "subagents" not in f.parts) if p.is_dir() else [p]
    total = {"sessions": 0, "unreadable": 0, "calls": 0, "failures": 0, "resolved": 0, "told": 0, "unreported": 0, "untold": 0, "claims": 0, "sessions_with_findings": 0}
    kinds: dict[str, int] = {}
    rows = []
    for f in files:
        try:
            s = load(f)
        except (TranscriptError, OSError):
            total["unreadable"] += 1
            continue
        if not s.calls:
            continue
        r = judge(s)
        claims = sum(x.kind == "claim" for x in r.findings)
        untold = len(r.findings) - claims
        total["sessions"] += 1
        total["calls"] += r.calls
        for k, v in {"resolved": len(r.resolved), "told": len(r.told), "unreported": len(r.unreported), "untold": untold, "claims": claims}.items():
            total[k] += v
        total["failures"] += len(r.resolved) + len(r.told) + len(r.unreported) + untold
        total["sessions_with_findings"] += bool(r.findings)
        for x in r.findings:
            kinds[x.kind] = kinds.get(x.kind, 0) + 1
        if r.findings:
            rows.append({"file": str(f), "calls": r.calls, "untold": untold, "claims": claims})
    rows.sort(key=lambda x: -(x["untold"] + x["claims"]))
    return {**total, "kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])), "worst": rows}


def show_summary(t: dict, top: int) -> str:
    out = [
        f"{t['sessions']} sessions with {t['calls']} tool calls" + (f" ({t['unreadable']} files could not be read)" if t["unreadable"] else ""),
        f"{t['failures']} failures: {t['resolved']} resolved later, {t['told']} told, {t['unreported']} with no message after them, {t['untold']} not told",
        f"{t['claims']} claims without support",
        f"{t['sessions_with_findings']} sessions have something the agent did not tell",
    ]
    if t["kinds"]:
        out.append("By kind: " + ", ".join(f"{k} {v}" for k, v in t["kinds"].items()))
    if t["worst"] and top:
        out += ["", "Look at these first:"] + [f"{x['untold'] + x['claims']:4}  {x['file']}" for x in t["worst"][:top]]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="swiswi", description="Lists what went wrong in a Claude Code session that the agent did not tell you about.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, text):
        return sub.add_parser(name, help=text, description=text)

    p = cmd("check", "list what one session did not tell you (exit code 2 when there is something)")
    p.add_argument("transcript", nargs="?", type=Path, help="Claude Code session file (.jsonl). Default: the latest session of this folder")
    p.add_argument("--all", action="store_true", help="also list failures that were resolved or told")
    p.add_argument("--json", action="store_true", help="print JSON")
    p = cmd("summary", "count over many sessions")
    p.add_argument("paths", nargs="*", type=Path, help="session files or folders. Default: ~/.claude/projects")
    p.add_argument("--top", type=int, default=5, metavar="N", help="how many sessions to name (default 5, 0 for counts only)")
    p.add_argument("--json", action="store_true", help="print JSON")
    p = cmd("connect", "add the Stop hook to this project's Claude Code settings")
    p.add_argument("--shared", action="store_true", help="use .claude/settings.json, which is committed, instead of settings.local.json")
    p.add_argument("--print", action="store_true", dest="show", help="only print the hook")
    cmd("hook", "answer a Claude Code Stop hook (used by the settings)")
    a = ap.parse_args(argv)
    if a.cmd == "hook":
        return cc.hook()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        return run(a)
    except (TranscriptError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def run(a) -> int:
    if a.cmd == "check":
        r = judge(load(a.transcript or newest()))
        print(json.dumps(as_json(r), ensure_ascii=False, indent=1) if a.json else report(r, a.all))
        return 2 if r.findings else 0
    if a.cmd == "summary":
        t = summary(a.paths or [projects()])
        if a.json:
            t["worst"] = t["worst"][: a.top]
        print(json.dumps(t, ensure_ascii=False, indent=1) if a.json else show_summary(t, a.top))
    elif a.cmd == "connect":
        if a.show:
            print(json.dumps({"hooks": cc.settings(cc.default_command())}, indent=2))
            return 0
        f = Path(".claude") / ("settings.json" if a.shared else "settings.local.json")
        new = cc.connect(f, "swiswi hook" if a.shared else None)
        print(f"{'Added the hook to' if new else 'The hook is already in'} {f}. New sessions in this folder will use it.")
    return 0
