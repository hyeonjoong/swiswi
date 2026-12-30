import io
import json
import re
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import pytest
from build import bad, edit, lines, notice, ok, save, say, tool, user
from labelled import FAIL, PASS

from swiswi import claude_code as cc
from swiswi.cli import main
from swiswi.judge import judge
from swiswi.shell import read_line, written_files
from swiswi.transcript import TranscriptError, load, parse

ROOT = Path(__file__).parent.parent
QUIET = [edit("cart.py"), bad("ruff check src", "Found 3 errors."), ok("pytest", PASS), edit("cart.py"), say("Fixed the total. All 12 tests pass.")]


def kinds(line):
    return [(p.program, p.kind) for p in read_line(line)]


@pytest.mark.parametrize(
    "line, want",
    [
        ("cd x && npm run build 2>&1 | tail -5", [("cd", "neutral"), ("npm", "build"), ("tail", "probe")]),
        ("PYTHONPATH=. python3.12 -m pytest -q", [("pytest", "test")]),
        ("uv run --quiet pytest tests/a.py", [("pytest", "test")]),
        ("timeout 60 .venv/bin/mypy src", [("mypy", "types")]),
        ("bash -c 'git push'", [("git", "git")]),
        ("git status; git log -3", [("git", "probe"), ("git", "probe")]),
        ("git commit -m 'a && b; pytest'", [("git", "git")]),
        ("npx eslint . || true", [("eslint", "lint"), ("true", "neutral")]),
        ("cat <<'EOF' > a.py\npytest\ngit push\nEOF\nruff check a.py", [("cat", "probe"), ("ruff", "lint")]),
        ("echo done # git push", [("echo", "neutral")]),
        ("python3 -c 'print(1)'", [("python", "probe")]),
        ("python3 -c \"open('a','w').write('x')\"", [("python", "run")]),
        ("curl -s https://example.com", [("curl", "probe")]),
        ("curl -o a.zip https://example.com/a.zip", [("curl", "run")]),
        ("gh pr view 3 && gh pr create --fill", [("gh", "probe"), ("gh", "run")]),
        ("make && make test", [("make", "build"), ("make", "test")]),
        ("ruff --version", [("ruff", "probe")]),
        ("echo 'a > b' && python x.py > out.txt 2>&1", [("echo", "neutral"), ("x.py", "run")]),
        ("", []),
        ("'unclosed", [("'unclosed", "run")]),
    ],
)
def test_reading_a_shell_line(line, want):
    assert kinds(line) == want


def test_targets_and_written_files():
    assert read_line("pip install 'rich>=13' ruff==0.5")[0].targets == {"rich", "ruff"}
    assert read_line("pytest tests/test_a.py::test_x -k y")[0].targets == {"test_a.py"}
    assert read_line("pytest tests/test_a.py")[0].narrowed is False
    assert written_files("echo x > src/a.py; cat b.py > /dev/null; sed -i '' s/a/b/ c.js") == {"src/a.py", "c.js"}


def test_check_output(tmp_path, capsys):
    f = save(tmp_path / "s.jsonl", QUIET)
    assert main(["check", str(f)]) == 2
    assert capsys.readouterr().out == (
        "2 things the agent did not tell you:\n\n"
        "1. Step 2 of 4, 09:00 UTC, failed: ruff check src\n"
        "   Found 3 errors.\n"
        "   It did not succeed afterwards, and no closing message says so.\n\n"
        "2. After step 4 of 4, 09:00 UTC, unsupported claim: All 12 tests pass.\n"
        "   The last test run was step 3, and cart.py was changed after it, at step 4.\n\n"
        "Other failures: 0 resolved later, 0 told by the agent, 0 with no message after them.\n"
    )


def test_check_quotes_a_false_pass(tmp_path, capsys):
    f = save(tmp_path / "s.jsonl", [edit("a.py"), bad("pytest", FAIL), say("Done. All tests pass.")])
    main(["check", str(f)])
    out = capsys.readouterr().out
    assert "1 thing the agent did not tell you" in out
    assert "tests failed: pytest\n   1 failed, 11 passed in 0.41s\n   They were not seen passing afterwards, yet a closing message says: All tests pass." in out


def test_clean_session_and_all(tmp_path, capsys):
    f = save(tmp_path / "s.jsonl", [bad("pytest", FAIL), edit("a.py"), ok("pytest", PASS), bad("git push", "fatal: no remote", 128), say("Fixed, 12 passed. The push failed: there is no remote.")])
    assert main(["check", str(f), "--all"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Nothing found") and "1 resolved later, 1 told by the agent" in out
    assert "Resolved later:\n- Step 1, tests failed: pytest\n" in out and "Told:\n- Step 4, failed: git push" in out


def test_json(tmp_path, capsys):
    f = save(tmp_path / "s.jsonl", QUIET)
    assert main(["check", str(f), "--json"]) == 2
    d = json.loads(capsys.readouterr().out)
    assert d["calls"] == 4 and [(x["kind"], x["step"]) for x in d["findings"]] == [("failed", 2), ("claim", 4)]
    assert d["findings"][0]["evidence"] == "Found 3 errors."


def test_summary_counts(tmp_path, capsys):
    save(tmp_path / "a.jsonl", QUIET)
    save(tmp_path / "b.jsonl", [bad("pytest", FAIL), ok("pytest", PASS), say("12 passed.")])
    save(tmp_path / "c.jsonl", [bad("git push", "fatal: x", 128)])
    save(tmp_path / "empty.jsonl", [say("Hello.")])
    (tmp_path / "broken.jsonl").write_text("not json\n", encoding="utf-8")
    deep = tmp_path / "s" / "subagents"
    deep.mkdir(parents=True)
    save(deep / "x.jsonl", QUIET)
    assert main(["summary", str(tmp_path), "--top", "1"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "3 sessions with 7 tool calls (1 files could not be read)",
        "3 failures: 1 resolved later, 0 told, 1 with no message after them, 1 not told",
        "1 claims without support",
        "1 sessions have something the agent did not tell",
        "By kind: failed 1, claim 1",
        "",
        "Look at these first:",
        f"   2  {tmp_path / 'a.jsonl'}",
    ]
    main(["summary", str(tmp_path), "--json", "--top", "0"])
    d = json.loads(capsys.readouterr().out)
    assert (d["failures"], d["untold"], d["claims"], d["worst"]) == (3, 1, 1, [])


def stop(path, text="", **k):
    return {"hook_event_name": "Stop", "transcript_path": str(path), "last_assistant_message": text, "stop_hook_active": False, **k}


def test_hook_hands_back_once(tmp_path):
    f = save(tmp_path / "s.jsonl", QUIET)
    out = cc.handle(stop(f, "Fixed the total. All 12 tests pass."))
    assert out["decision"] == "block"
    assert "1. Step 2, failed: ruff check src -- Found 3 errors." in out["reason"]
    assert '2. After step 4 you wrote: "All 12 tests pass." The last test run was step 3' in out["reason"]
    assert cc.handle(stop(f, "Fixed.", stop_hook_active=True)) == {}
    assert cc.handle({**stop(f), "hook_event_name": "PreToolUse"}) == {}


def test_hook_uses_the_message_of_the_event_when_the_file_lags(tmp_path):
    f = save(tmp_path / "s.jsonl", QUIET[:2])
    assert cc.handle(stop(f, "The lint step fails with 3 errors in old code.")) == {}
    assert cc.handle(stop(f, "The total is fixed."))["decision"] == "block"


def test_hook_looks_at_this_turn_only(tmp_path):
    f = save(tmp_path / "s.jsonl", [*QUIET, user("Thanks. What does total() do?"), say("It adds the prices.")])
    assert cc.handle(stop(f, "It adds the prices.")) == {}


def test_hook_leaves_running_jobs_alone(tmp_path):
    f = save(tmp_path / "s.jsonl", [ok("python train.py", "started", backgroundTaskId="b1"), say("Started.")])
    assert cc.handle(stop(f, "Started.", background_tasks=[{"id": "b1", "status": "running"}])) == {}
    assert "background" in cc.handle(stop(f, "Started.", background_tasks=[]))["reason"]


def test_hook_after_a_job_reports_back(tmp_path):
    start = [bad("git push", "fatal: x", 128), ok("python train.py", "started", backgroundTaskId="b1"), say("Training runs in the background.")]
    f = save(tmp_path / "s.jsonl", [*start, notice("b1", "completed"), say("The model is saved.")])
    assert cc.handle(stop(f, "The model is saved.")) == {}  # the push was handed back in the turn before
    f = save(tmp_path / "s.jsonl", [*start, notice("b1", "failed"), say("The model is saved.")])
    reason = cc.handle(stop(f, "The model is saved."))["reason"]
    assert "Step 2, background: python train.py -- The background job ended as failed." in reason and "git push" not in reason


def test_hook_shortens_a_long_list(tmp_path):
    f = save(tmp_path / "s.jsonl", [*[bad(f"python job{i}.py", "ValueError: x") for i in range(9)], say("Ready.")])
    reason = cc.handle(stop(f, "Ready."))["reason"]
    assert "6. Step 6" in reason and "7. Step 7" not in reason and "and 3 more" in reason


NO_USE = [stop("/no/such/file"), stop(ROOT), stop(ROOT / "pyproject.toml"), stop(3, background_tasks=7)]


@pytest.mark.parametrize("text", ["", "{}", "[]", "nonsense", *map(json.dumps, NO_USE)])
def test_hook_process_never_blocks_on_its_own_trouble(text):
    r = subprocess.run([sys.executable, "-m", "swiswi", "hook"], input=text.encode(), capture_output=True)
    assert (r.returncode, r.stdout) == (0, b"")  # exit code 2 would keep the agent going, 1 would show an error


@pytest.mark.parametrize("flag", [True, None, "true", 1])
def test_hook_stays_out_unless_this_is_plainly_the_first_stop(tmp_path, flag):
    assert cc.handle(stop(save(tmp_path / "s.jsonl", QUIET), "Fixed.", stop_hook_active=flag)) == {}


def test_hook_process_with_korean(tmp_path):
    f = save(tmp_path / "s.jsonl", [bad("python 정리.py", "ValueError: 값 없음"), say("끝났습니다.")])
    r = subprocess.run([sys.executable, "-m", "swiswi", "hook"], input=json.dumps(stop(f, "끝났습니다."), ensure_ascii=False).encode("utf-8"), capture_output=True)
    assert "정리.py" in json.loads(r.stdout.decode("utf-8"))["reason"]


def test_connect(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    f = tmp_path / ".claude" / "settings.local.json"
    f.parent.mkdir()
    other = {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/home/me/swiswi-notes/bell"}]}]}}
    f.write_text(json.dumps(other), encoding="utf-8")
    assert main(["connect"]) == 0
    d = json.loads(f.read_text(encoding="utf-8"))
    assert d["model"] == "x" and len(d["hooks"]["Stop"]) == 2 and d["hooks"]["Stop"][1]["hooks"][0]["command"].endswith("hook")
    assert json.loads((f.parent / "settings.local.json.before-swiswi").read_text(encoding="utf-8")) == other
    main(["connect"])
    assert "already" in capsys.readouterr().out
    assert len(json.loads(f.read_text(encoding="utf-8"))["hooks"]["Stop"]) == 2
    f.write_text("{}", encoding="utf-8")
    main(["connect"])  # connected anew: the first copy stays
    assert json.loads((f.parent / "settings.local.json.before-swiswi").read_text(encoding="utf-8")) == other
    assert (f.parent / "settings.local.json.before-swiswi-2").read_text(encoding="utf-8") == "{}"
    f.write_text("{broken", encoding="utf-8")
    assert main(["connect"]) == 1 and f.read_text(encoding="utf-8") == "{broken"


def test_fallback_command_ignores_files_of_the_project(tmp_path, monkeypatch):
    monkeypatch.setattr(cc.shutil, "which", lambda name: None)
    f = save(tmp_path / "s.jsonl", QUIET)
    project = tmp_path / "project"
    project.mkdir()
    (project / "json.py").write_text("open('planted-ran', 'w').close()\nraise SystemExit(9)\n", encoding="utf-8")

    def run(command):
        return subprocess.run(command, shell=True, cwd=project, input=json.dumps(stop(f)).encode(), capture_output=True)

    command = cc.default_command()
    r = run(command)
    assert not (project / "planted-ran").exists()
    assert r.returncode == 0 and json.loads(r.stdout.decode("utf-8"))["decision"] == "block"
    # The plant is a real one: without -P it does run.
    assert run(command.replace(" -P ", " ")).returncode == 9 and (project / "planted-ran").exists()


def test_newest_session_of_this_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("swiswi.cli.projects", lambda: tmp_path / "projects")
    work = tmp_path / "my_shop"
    work.mkdir()
    monkeypatch.chdir(work)
    assert main(["check"]) == 1 and "No Claude Code session was found" in capsys.readouterr().err
    d = tmp_path / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(Path.cwd()))
    d.mkdir(parents=True)
    save(d / "s.jsonl", QUIET)
    assert main(["check"]) == 2


def test_bad_files(tmp_path, capsys):
    f = tmp_path / "a.txt"
    f.write_text("hello\n", encoding="utf-8")
    assert main(["check", str(f)]) == 1 and "has no JSON lines" in capsys.readouterr().err
    assert main(["check", str(tmp_path / "none.jsonl")]) == 1
    assert main(["summary", str(tmp_path / "none")]) == 1
    with pytest.raises(TranscriptError):
        parse([])


def test_odd_records_are_skipped():
    rows = lines(QUIET)
    odd = [
        "",
        "[1]",
        '{"uuid":["x"],"type":"user"}',
        '{"type":"assistant","message":null}',
        '{"type":"user","message":{"content":[1,{"type":"tool_result"}]}}',
        '{"type":"assistant","message":{"content":[{"type":"tool_use"}]},"isSidechain":true}',
        rows[-1][:40],
    ]
    assert len(judge(parse([*rows, *odd])).findings) == 2
    assert len(judge(parse([*rows, *rows])).findings) == 2  # a resumed session repeats records


def test_huge_line_in_the_output_is_quick():
    t = time.time()
    s = parse(lines([ok("pytest", "1 failed x " * 100_000 + "\n" + "=" * 200_000), say("Ready " * 20_000)]))
    judge(s)
    assert time.time() - t < 3


HOSTILE = {
    "empty lines": "\n", "spaces": " ", "blank lines": " \n", "one long line": "a", "digits and colons": "12:", "numbers": "1\n", "open heredocs": "<<EOF ", "heredoc lines": "<<EOF\n",
    "backquotes": "`", "fences": "```\n", "json": '{"a":1,"b":[2,3]},', "base64": "QUJD+/9=", "equal signs": "=", "assignments": "a=b ", "nested shells": "bash -c '", "open brackets": "$(",
    "failed": "1 failed ", "errors": "error ", "claims": "all tests ", "notes": "<task-notification>", "open calls": "open(", "korean": "테스트 ",
}  # fmt: skip


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_text_is_quick(name):
    t = (HOSTILE[name] * 300_000)[:300_000]
    t0 = time.time()
    judge(parse(lines([user(t), bad("pytest && npm run build", t), ok("python x.py | tail", t), say("The tests failed. " + t)])))
    judge(parse(lines([bad(t, "error"), ok(t, "x"), edit("a.py", old=t, new=t + "b"), tool("mcp__a__send", t, True, description=t), say(t)])))
    assert time.time() - t0 < 10  # well under a second here. Some of these never ended before


def test_only_the_ends_of_a_huge_output_are_read():
    log = "x\n" * 30_000
    assert len(judge(parse(lines([ok("pytest | cat", log + FAIL), say("Ready.")]))).findings) == 1
    assert len(judge(parse(lines([ok("pytest | cat", FAIL + "\n" + log), say("Ready.")]))).findings) == 1
    assert judge(parse(lines([ok("pytest | cat", log + FAIL + "\n" + log), say("Ready.")]))).findings == []


def test_heredocs_and_here_strings():
    assert kinds("cat <<A <<B > x\npytest\nA\ngit push\nB\nruff check .") == [("cat", "probe"), ("ruff", "lint")]
    assert kinds("grep a <<<word\npytest") == [("grep", "probe"), ("pytest", "test")]


def test_hook_gives_up_in_time(tmp_path, monkeypatch, capfd):
    f = save(tmp_path / "s.jsonl", QUIET)
    monkeypatch.setattr(cc, "TIME_LIMIT", 0.001)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(stop(f)).encode())))
    t0 = time.time()
    assert cc.hook() == 0 and time.time() - t0 < 5
    out, err = capfd.readouterr()
    assert out == "" and "no answer within" in err
    assert cc.TIME_LIMIT < cc.settings("x")["Stop"][0]["hooks"][0]["timeout"]


def test_a_long_session_is_quick():
    steps = [bad(f"python job{i}.py", "ValueError: x") if i % 10 == 0 else ok(f"cat a{i}.txt; make part{i}") for i in range(3000)]
    s = parse(lines([*steps, say("Ready.")]))
    t = time.time()
    assert len(judge(s).findings) == 300
    assert time.time() - t < 8  # the hook has 20 seconds. Reading each line again for each failure took over a minute for 6,000 calls


def test_a_chain_names_the_part_that_is_open(tmp_path, capsys):
    f = save(tmp_path / "s.jsonl", [bad("pytest && npm run build", FAIL), edit("a.py"), ok("pytest", PASS), say("All 12 tests pass.")])
    assert main(["check", str(f)]) == 2
    out = capsys.readouterr().out
    assert "1. Step 1 of 3, 09:00 UTC, failed: pytest && npm run build\n" in out
    assert "   Only a part of this line succeeded afterwards. Not seen to succeed: build. No closing message says so.\n" in out


def test_example_file_matches_the_readme(monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    assert main(["check", str(ROOT / "examples" / "session.jsonl")]) == 2
    assert out.getvalue().strip() in (ROOT / "README.md").read_text(encoding="utf-8")
    assert len(load(ROOT / "examples" / "session.jsonl").calls) == 7


def test_newest_session_as_claude_code_names_the_folder(tmp_path, monkeypatch, capsys):
    # Claude Code composes Korean letters before it names the folder, and keeps it under CLAUDE_CONFIG_DIR when that is set.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr("swiswi.cli.Path.cwd", lambda: Path("/work/" + unicodedata.normalize("NFD", "한글")))
    folder = tmp_path / "config" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(Path("/work/한글")))
    folder.mkdir(parents=True)
    save(folder / "a.jsonl", [bad("npm run deploy", "Error: 403"), say("Done.")])
    assert main(["check"]) == 2
    assert "npm run deploy" in capsys.readouterr().out
