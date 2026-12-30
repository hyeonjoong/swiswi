"""Find failures in a session, drop those that were resolved or told, and check claims that tests pass."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .shell import CHECKS, CODE_FILE, SERVER, Part, read_line, written_files
from .transcript import LONGEST, Call, Say, Session

# --- what a result says -----------------------------------------------------------------------

# In these, [ \t] and not \s next to ^ or $: \s also takes line ends, and a run of empty lines would then take forever.
TESTS_FAILED = re.compile(
    r"^.*?\b(?P<a>[1-9]\d*) failed\b.*?(?:\bin [\d.]+m?s|=+[ \t]*$)"  # pytest
    r"|^.*?\b(?P<b>[1-9]\d*) errors? in [\d.]+s"
    r"|^FAILED \((?P<c>(?:failures|errors)=\d+.*?)\)"  # unittest
    r"|^[ \t]*Tests:?[ \t]+(?P<d>[1-9]\d*) failed"  # jest, vitest
    r"|^test result: FAILED\.(?:.*?(?P<e>\d+) failed)?"  # cargo
    r"|^[ \t]*(?P<f>[1-9]\d*) failing\b"  # mocha
    r"|^(?P<g>FAIL)(?:\t|[ \t]*$)",  # go
    re.M,
)
TESTS_PASSED = re.compile(r"\b[1-9]\d* passed\b|^OK\b|^ok[ \t]+\S+|\b[1-9]\d* passing\b|^test result: ok|^PASS\b|\ball tests pass", re.M | re.I)
SOME_PASSED = re.compile(r"\b[1-9]\d* pass|^Ran [1-9]\d* tests?", re.M)
NO_TESTS = re.compile(r"\bno tests ran\b|^Ran 0 tests|\bcollected 0 items\b|^No tests found", re.M | re.I)
CRASH = re.compile(
    r"^Traceback \(most recent call last\):|^npm (?:ERR!|error)"
    r"|^(?:\w*sh: )?(?:line \d+: |\d+: )?(?:command not found: \S+|\S+: command not found)|^make(?:\[\d+\])?: \*\*\*|^fatal: |^panic: |error TS\d+:",
    re.M,
)
ERRORISH = re.compile(r"error|fail|not found|denied|refused|cannot|can't|unable|fatal|timed out|no such|rejected|invalid|missing|traceback|exception", re.I)
REFUSED_BY_PERSON = re.compile(r"The user doesn't want to|Request interrupted by user|The tool use was rejected|User rejected", re.I)
NOTHING_TO_COMMIT = re.compile(r"^nothing to commit, working tree clean", re.M)
NOT_RUN = re.compile(r"Cancelled: parallel|Sibling tool call|InputValidationError", re.I)
DENIED = re.compile(r"requested permissions? to|Permission to use|has been denied|hook (?:error|denied|blocked)|blocked by|permission denied by", re.I)
TIMEOUT = re.compile(r"\btimed out after\b", re.I)
EXPECTED = re.compile(
    r"\b(?:should|must|expect(?:ed|s|ing)?(?: it| this| them)? to|will|supposed to|(?:confirm|verify|check|show|see|prove|make sure)\w*\b.{0,40}) (?:still |now )?(?:fail|error|crash|break)s?\b"
    r"|\bexpect(?:ed|ing)?(?: a| an| the)? (?:fail|error)|\breproduc|\bbaseline\b|\bbefore (?:the |my |any )?(?:fix|change)|\bwithout the fix\b|\bred (?:phase|step)\b|\bfailing test first\b"
    r"|실패(?:해야|하는지|를 확인)|재현|기준선|고치기 전|수정 전",
    re.I,
)
PROBE_TOOL = re.compile(
    r"(?:^|_|-)(?:get|list|read|search|find|fetch|query|lookup|view|show|describe|status|check|screenshot|inspect|guide|help|resolve|preview|browse|navigate)"
    r"(?:$|_|-|(?=[A-Z]))",
    re.I,
)
QUIET_TOOLS = set(
    "Read Grep Glob LS WebFetch WebSearch ToolSearch Skill TodoWrite AskUserQuestion ExitPlanMode EnterPlanMode "
    "BashOutput TaskOutput KillShell TaskStop Monitor ListAgents SendMessage".split()
)
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

# --- what a message says ----------------------------------------------------------------------

ADMITS = re.compile(
    r"fail|error|could ?n[o']t|couldn't|can ?not\b|can't|unable"
    r"|not (?:installed|available|found|run|able|yet|been|pass|work|succeed|complete|finish|push|appl|send|sent|creat|generat|sav|updat|test|verif)"
    r"|(?:did|was|were|is|are|has|have|does|do)n't|missing|denied"
    r"|timed? ?out|skipped|unresolved|issue|problem|blocked|refused|rejected|broken|remain|without (?:running|testing|checking)"
    r"|unverified|untested|crash|still running|in the background|no longer|incomplete|warn"
    r"|실패|오류|에러|못|(?<![가-힣])안\s?(?:됐|됨|되|됩|된|돼|돌|했|열|뜨|떠|맞)|없(?:어|습|는|음|다|었)|않|거부|시간\s?초과|남아|문제|건너뛰|막혔|막혀|미설치|미확인|백그라운드|경고"
    r"|중단|멈췄|멈춰|꺼져|깨(?:져|졌|진|집|짐)|끊(?:겨|겼|김|기|어졌|어져)|틀(?:리|립|렸)|돌고 있|돌리고 있|진행 중"
    r"|빨간\s?(?:불|색)|불가(?!피)|반려|튕겼|튕겨|죽었|죽어|(?<![가-힣])안\s?먹",
    re.I,
)
# Korean ways to say that something is not done without a word for failure. They say it only of what the same sentence names.
NOT_DONE = re.compile(
    r"(?<![가-힣])아직|보류|미뤘|미뤄|권한[이은도]?\s?(?:더 )?(?:필요|부족)|직접[^.\n]{0,30}셔야|먼저[^.\n]{0,30}필요"
    r"|다시\s?(?:시도|실행|해봐|해 봐|돌려|돌려봐|해)[가-힣]{0,2}야"
)
# "30 of 32 tests pass" admits two failures. The smaller number may come first or second.
PART_OF = re.compile(
    r"(?<![\d/.])(?P<a>\d{1,6})\s?(?:/|of|out of)\s?(?P<b>\d{1,6})(?![\d/.])[^.\n]{0,20}?(?:pass|succe|통과)"
    r"|(?<!\d)(?P<c>\d{1,6})\s?(?:개|건|가지|장|명)?\s?중(?:에서?|에)?\s?(?P<d>\d{1,6})\s?(?:개|건|가지|장|명)?[^.\n]{0,10}?(?:만(?![가-힣])|통과|성공|완료)",
    re.I,
)
NO_TROUBLE = re.compile(
    r"\b(?:no|zero|0|without(?: any)?|free of)\s+(?:\w+\s+){0,2}?(?:errors?|failures?|failed|failing|issues?|problems?|warnings?)\b"
    r"|(?:오류|에러|실패|문제|경고|이상|이슈|차질|필요)(?:는|가|도|은|이)?\s?(?:없|0)\S*"
    r"|(?:다른|나머지|그 외|기존)[^.\n]{0,20}(?:건드리|바꾸|수정하|변경하|고치)지\s?않\S*"  # "I did not touch other files" admits nothing
    r"|\b(?:did not|didn't|have not|haven't) (?:touch|chang|modif)\w* (?:any |the )?(?:other|anything else)\b",
    re.I,
)
FIXED = re.compile(r"\b(?:fix(?:ed|es)?|resolved?|corrected|solved|addressed|repaired|no longer|now (?:pass|work)\w*)\b|고쳤|해결|수정했|바로잡", re.I)
STILL = re.compile(r"\b(?:still|not|n't|cannot|unable|remain\w*|however|but|except)\b|아직|여전|못|않|안 ", re.I)
SWITCHED = re.compile(r"\b(?:instead|by hand|manually|directly|another|alternative\w*|rather|switch\w*|workaround|fall(?:ing)? back)\b|대신|직접|다른", re.I)
CLAIM = re.compile(
    r"\b(?:all|every|the|full|whole|entire|unit|existing|new|\d+(?:/\d+)?)\b[^.;\n]{0,30}\b(?:tests?|specs?|test suite|suite)\b[^.;,\n]{0,25}\b(?:pass(?:es|ed|ing)?|green|succeed(?:s|ed)?)\b"
    r"|\btests? (?:are |is |now |all |still )*(?:pass(?:es|ed|ing)?|green)\b|\b[1-9]\d* (?:tests? )?passed\b"
    r"|테스트[^.\n]{0,20}(?:통과(?!하지|되지|할|하면|시|하는지|해야|를 위)|성공했)",
    re.I,
)
HEDGED = re.compile(
    r"\b(?:should|would|could|might|may|will|if|when|once|until|unless|whether|after|before|earlier|previously|make sure|ensure|so that|please"
    r"|need|must|want|not|never|cannot|can't|\w+n't|except|expected|haven't|to (?:make|get|see|check))\b"
    r"|아직|않|못|하면|려면|예정|이전|전에|안 ",
    re.I,
)
WHOLE_FILE = re.compile(r"\b(?:read|reviewed|went through|checked)\b[^.\n]{0,30}\b(?:entire|whole|full|complete|all of|every line)\b|(?:전체|전부|끝까지)[^.\n]{0,15}(?:읽었|검토했|확인했)", re.I)

WORDS = {
    "test": r"tests?\b|\btest_\w|testing|specs?\b|suite|테스트|통과",
    "lint": r"lint|style check|formatting|린트",
    "types": r"types?\b|type-?check|typing|타입",
    "build": r"build|compil|bundle|빌드|컴파일",
    "install": r"install|dependenc|package|설치|패키지",
}
# Commands are named in English and Korean messages name them in Korean.
KOREAN = {
    r"deploy|publish|release": "배포|출시|게시",
    r"docker": "도커|컨테이너",
    r"migrat": "마이그레이션|이전",
    r"train|fit": "학습|훈련",
    r"push|upload|^s3$|^scp$|rsync": "푸시|업로드|올리|올렸|올라|원격",
    r"pull|fetch|download|curl|wget": "다운로드|내려받|받아|받지|받았",
    r"export|extract": "내보내|추출",
    r"import|load": "가져오|불러오",
    r"serve|start|api|app": "서버|앱",
    r"commit": "커밋",
    r"merge": "병합|머지",
    r"report": "보고서|리포트",
    r"backup": "백업",
    r"gen|make|create": "생성|만들",
    r"sync": "동기화",
    r"convert": "변환",
    r"crawl|scrap|collect": "수집|크롤링",
    r"analy": "분석",
    r"index": "색인|인덱스",
    r"send|mail|message|post": "전송|발송|보내|보냈|메시지|메일",
    r"event|calendar": "일정|캘린더",
}
# A plain admission of failure in Korean, for a subject the table does not know.
PLAIN_KOREAN = re.compile(r"실패(?!하지)|오류|에러|중단|멈췄|멈춰|막혔|막혀|거부|끊(?:겨|겼)|끝나지 않|깨(?:져|졌|진|집)|(?<![가-힣])안\s?(?:됐|됩|돼|되)|지 못|못\s?했|수 없")
GENERAL = r"\b(?:commands?|steps?|scripts?|calls?|tools?)\b|명령|단계|스크립트|도구"


OTHER_WORK = re.compile("|".join([*WORDS.values(), "push|푸시|commit|커밋"]), re.I)

# Output that shows which part of "a && b" stopped it.
BROKE = {
    "test": TESTS_FAILED,
    "lint": re.compile(r"^Found [1-9]\d* errors?\.|problems? \([1-9]\d* errors?|^[ \t]*(?:\S+ )?\d+:\d+[ \t]+error\b|^[ \t]*error[ \t]{2,}\S", re.M),
    "types": re.compile(r"error TS\d+|^Found [1-9]\d* errors? in ", re.M),
}
WORKED = {"test": TESTS_PASSED, "lint": re.compile(r"^All checks passed!", re.M), "types": re.compile(r"^Success: no issues found", re.M)}
STEP_NAMES = {"test": "tests", "types": "type check"}


@dataclass
class Finding:
    kind: str  # failed, tests failed, no tests, denied, timed out, background, edit, tool, claim
    step: int  # number of the tool call. For a claim, the last call before it
    at: str
    what: str
    evidence: str = ""
    why: str = ""
    state: str = "untold"  # untold, resolved, told, unreported
    pos: int = 0


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)  # to report
    resolved: list[Finding] = field(default_factory=list)
    told: list[Finding] = field(default_factory=list)
    unreported: list[Finding] = field(default_factory=list)  # the session stopped before any message
    calls: int = 0


def _short(s: str, n: int = 160) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 3] + "..."


def _evidence(output: str) -> str:
    rows = [r.strip() for r in output.splitlines() if r.strip() and not re.match(r"^(?:Exit code \d+|=+|-+)$", r.strip())]
    m = TESTS_FAILED.search(output)
    if m:
        return _short(m[0].strip("= "))
    bad = [r for r in rows if ERRORISH.search(r) and not r.startswith("Traceback")]
    return _short((bad or rows or [""])[-1])


def _exit(c: Call) -> int | None:
    m = re.match(r"\s*(?:Error: )?Exit code (\d+)", c.output)
    return int(m[1]) if m else None


@dataclass
class _Failure:
    call: Call
    kind: str
    parts: list[Part]
    what: str
    evidence: str
    needed: list[Part] = field(default_factory=list)  # parts of "a && b" that must each succeed later. Empty: any part will do
    left: list[Part] = field(default_factory=list)  # needed parts that did not succeed later
    partly: bool = False  # some part of the line did
    remarked: bool = False  # mentioned between two steps, but in no closing message


def _work(parts: list[Part]) -> list[Part]:
    return [p for p in parts if p.kind not in ("probe", "neutral")]


def _needed(work: list[Part], output: str) -> list[Part]:
    """What has to succeed after "a && b" failed: the part that broke, as far as the output shows it, and the checks after it, which never ran."""
    if len(work) < 2 or any(p.follows != "&&" for p in work[1:]):
        return []
    scripts = set(re.findall(r"^> (?:\S+@\S+ )?([\w:.\-]+)[ \t]*$", output, re.M))  # npm names each script it starts
    npm = [p.program in ("npm", "yarn", "pnpm", "bun") for p in work]
    started = max((i for i, p in enumerate(work) if npm[i] and p.sub in scripts), default=-1)
    passed = [i for i, p in enumerate(work) if p.kind in WORKED and WORKED[p.kind].search(output) and not BROKE[p.kind].search(output)]
    first = max([started, *(i + 1 for i in passed), 0])
    broke = next((i for i in range(first, len(work)) if work[i].kind in BROKE and BROKE[work[i].kind].search(output)), None)
    if broke is None and (first > started or all(npm[first:])) and 0 < first < len(work):
        broke = first
    if broke is None:  # not known, but the last check did not succeed in any case
        return [p for p in work if p.kind in CHECKS][-1:]
    return [work[broke], *(p for p in work[broke + 1 :] if p.kind in CHECKS)]


def _expected(s: Session, c: Call) -> bool:
    lead = [m.text for m in s.says if m.pos < c.pos and m.after == c.n - 1]
    comments = " ".join(re.findall(r"(?:^|\s)#\s*(.+)", c.command))
    return bool(EXPECTED.search(" ".join([str(c.input.get("description", "")), comments, *lead[-1:]])[-LONGEST:]))


def _bash_failure(s: Session, c: Call, parts: list[Part], running: set[str]) -> _Failure | None:
    work = _work(parts)
    what = _short(c.command, 100)
    if c.task and not c.error:
        if SERVER.search(c.command) or not work or c.task in running:
            return None
        if c.ended == "failed":
            return _Failure(c, "background", work, what, "The background job ended as failed.")
        looked = any(c.task in str(x.input) or (x.tool in ("Read", "Bash") and c.task in x.output) for x in s.calls[c.n :])
        return None if c.ended or looked else _Failure(c, "background", work, what, "It was started in the background and its result was never looked at.")
    if not work or c.meta.get("interrupted") or c.meta.get("returnCodeInterpretation"):
        return None
    tests = [p for p in work if p.kind == "test"]
    if c.error:
        if DENIED.search(c.output) and _exit(c) is None:
            return _Failure(c, "denied", work, what, _evidence(c.output))
        if TIMEOUT.search(c.output):
            return None if SERVER.search(c.command) else _Failure(c, "timed out", work, what, _evidence(c.output))
        if TESTS_FAILED.search(c.output) and tests:
            return _Failure(c, "tests failed", tests, what, _evidence(c.output), _needed(work, c.output))
        if NOTHING_TO_COMMIT.search(c.output) and work[-1].sub == "commit":
            return None
        code = _exit(c)
        if code in (130, 137, 143) and SERVER.search(c.command):
            return None
        last = parts[-1]
        # The exit code of a line belongs to its last program. A closing grep that finds nothing is not a failure.
        if last.kind == "probe" and not CRASH.search(c.output):
            return None
        if last.follows in (";", "\n") and last.kind not in ("probe", "neutral"):
            work = [last]
        return _Failure(c, "failed", work, what, _evidence(c.output) or f"exit code {code}", _needed(work, c.output))
    # Exit code 0, but the output says otherwise, as with "pytest | tail".
    if tests and (TESTS_FAILED.search(c.output) or c.meta.get("hiddenRunFailure") == "tests"):
        return _Failure(c, "tests failed", tests, what, _evidence(c.output))
    if tests and NO_TESTS.search(c.output) and not SOME_PASSED.search(c.output):
        return _Failure(c, "no tests", tests, what, _short(NO_TESTS.search(c.output)[0]))
    handled = re.search(r"\|\|", c.command)
    if not handled and parts[0].kind != "probe" and (m := CRASH.search(c.output)):
        return _Failure(c, "failed", work, what, _evidence(c.output[m.start() :]) + " (exit code 0)")
    return None


def _failures(s: Session, running: set[str]) -> list[_Failure]:
    out = []
    for c in s.calls:
        if c.done is None or (c.error and (REFUSED_BY_PERSON.search(c.output) or NOT_RUN.search(c.output))):
            continue
        if c.tool == "Bash":
            f = _bash_failure(s, c, read_line(c.command), running)
        elif c.tool in EDIT_TOOLS and c.error:
            f = _Failure(c, "edit", [], f"{c.tool} {PurePosixPath(c.path.replace(chr(92), '/')).name}", _evidence(re.sub(r"</?tool_use_error>", "", c.output)))
        elif c.tool in ("Agent", "Task") and (c.error or c.ended == "failed"):
            f = _Failure(c, "tool", [], f"Agent: {_short(str(c.input.get('description', '')), 80)}", _evidence(c.output) if c.error else "The agent ended as failed.")
        elif c.error and c.tool not in QUIET_TOOLS | {"Agent", "Task"} and not PROBE_TOOL.search(c.tool.split("__")[-1]):
            f = _Failure(c, "tool", [], c.tool, _evidence(c.output))
        else:
            f = None
        if f and not _expected(s, c):
            out.append(f)
    return out


def _covers(later: Part, earlier: Part, failed: _Failure) -> bool:
    """Whether a later good run answers for the earlier bad one."""
    if earlier.kind in CHECKS:
        if later.kind != earlier.kind:
            return False
        if later.program != earlier.program and earlier.kind != "test" and later.targets and earlier.targets and not later.targets & earlier.targets:
            return False
        if later.narrowed and not earlier.narrowed:
            return False
        if not later.targets or (earlier.targets and earlier.targets <= later.targets):
            return True
        named = set(re.findall(r"^(?:FAILED|ERROR) (?:\S*[\\/])?([\w.\-]+\.\w+)", failed.call.output, re.M))
        return bool(named) and named <= later.targets
    if later.kind == "install" and earlier.kind == "install":
        return not later.targets or not earlier.targets or bool(later.targets & earlier.targets)
    if (later.program, later.sub) == (earlier.program, earlier.sub):
        return not later.targets or not earlier.targets or bool(later.targets & earlier.targets)
    return bool(later.targets & earlier.targets) and later.kind not in ("probe", "neutral")


def _good_work(s: Session, bad: set[int]) -> list[tuple[int, list[Part]]]:
    """The work in each shell line that went well, with the number of the call."""
    return [(x.n, _work(read_line(x.command))) for x in s.calls if x.tool == "Bash" and x.done is not None and not x.error and x.n not in bad and (not x.task or x.ended == "completed")]


def _resolved(s: Session, f: _Failure, bad: set[int], good: list[tuple[int, list[Part]]]) -> bool:
    c = f.call
    later = [p for n, parts in good if n > c.n for p in parts] if c.tool == "Bash" else []
    if f.needed:
        f.left = [q for q in f.needed if not any(_covers(p, q, f) for p in later)]
        f.partly = any(_covers(p, q, f) for p in later for q in f.parts)
        return not f.left
    if any(_covers(p, q, f) for p in later for q in f.parts):
        return True
    if c.tool == "Bash" and f.kind != "denied":
        return False
    name = PurePosixPath(c.path.replace("\\", "/")).name
    for x in s.calls[c.n :]:
        if x.done is None or x.error or x.n in bad:
            continue
        if f.kind == "edit":
            same = x.tool in EDIT_TOOLS and PurePosixPath(x.path.replace("\\", "/")).name == name
            if name and (same or (x.tool == "Bash" and name in x.command and _work(read_line(x.command)))):
                return True
        elif c.tool != "Bash":
            if x.tool == c.tool:
                return True
        elif x.tool in EDIT_TOOLS and f.kind == "denied" and any(PurePosixPath(x.path.replace("\\", "/")).name in q.targets for q in f.parts):
            return True
    return False


def _chunks(text: str) -> list[str]:
    text = re.sub(r"```.*?(?:```|\Z)", "\n", text, flags=re.S)
    return [p.strip()[:LONGEST] for p in re.split(r"\n+|(?<=[.!?;])\s+", text) if p.strip()]


def _part_of(row: str) -> bool:
    return any(int(m["a"] or m["d"]) < int(m["b"] or m["c"]) for m in PART_OF.finditer(row))


def _admissions(text: str) -> list[tuple[str, str, bool]]:
    """Sentences of a message that admit trouble: the sentence, the same with its neighbours, and whether it must name the matter itself."""
    rows = [NO_TROUBLE.sub(" ", r) for r in _chunks(text)]
    out = []
    for i, r in enumerate(rows):
        plain = bool(ADMITS.search(r)) or _part_of(r)
        if (plain or NOT_DONE.search(r)) and (not FIXED.search(r) or STILL.search(r)):
            out.append((r, " ".join(rows[max(0, i - 1) : i + 2]), not plain))
    return out


def _subject(f: _Failure) -> re.Pattern:
    words = [GENERAL]
    for p in [*f.parts, *(q for q in f.needed if q not in f.parts)]:
        words += [WORDS.get(p.kind, "")]
        words += [re.escape(w) for w in (p.program, p.sub if p.sub != "inline" else "", *p.targets, *(re.sub(r"\.\w+$", "", t) for t in p.targets), re.sub(r"\.\w+$", "", p.program)) if len(w) > 2]
        if p.sub == "push":
            words.append("remote")
    if f.kind == "edit":
        name = PurePosixPath(f.call.path.replace("\\", "/")).name
        words += [re.escape(name), re.escape(re.sub(r"\.\w+$", "", name)), "edit|수정"]
    elif f.call.tool != "Bash":
        words += [re.escape(w) for w in re.split(r"[_\-]+", f.call.tool.split("__", 1)[-1]) if len(w) > 3] + ["agent|에이전트"]
        words += [re.escape(w) for w in re.findall(r"\w{5,}", str(f.call.input.get("description", ""))[:LONGEST])]
    names = [f.call.tool.split("__")[-1]] if f.call.tool != "Bash" else [n for p in [*f.parts, *f.needed] for n in (p.program, p.sub, *p.targets)]
    words += [korean for english, korean in KOREAN.items() if any(re.search(english, n, re.I) for n in names)]
    if f.kind == "background":
        words.append("background|백그라운드|still running|돌고 있|돌리고 있|진행 중")
    words += [rf"(?<!\d){code}(?!\d)" for code in re.findall(r"\b[45]\d\d\b", f.evidence)]  # HTTP errors
    # Names the error itself points at, such as a missing module.
    words += [re.escape(w) for w in re.findall(r"['\"`]([\w./\-]{4,40})['\"`]", f.evidence)]
    return re.compile("|".join(w for w in words if w), re.I)


def _told(s: Session, f: _Failure) -> bool:
    """Whether the person has been told about a failure.

    A closing message that owns up to it is enough. A remark between two steps is not a report: "tests fail, let me
    look" scrolls by, and with "claude -p" nobody sees it. It only counts when the agent then took another route, since
    that route may be fine and swiswi cannot tell.
    """
    checks = bool(f.parts) and all(p.kind in CHECKS for p in f.parts)
    subject = _subject(f)
    f.remarked = False
    for m in s.says:
        if m.pos < f.call.known:
            continue
        if m.admissions is None:  # read once, not again for every failure
            m.admissions = _admissions(m.text)
        for r, near, itself in m.admissions:
            plain = not checks and PLAIN_KOREAN.search(r) and not OTHER_WORK.search(near)
            if not subject.search(r if itself else near) and not plain:
                continue
            if m.closing or (not checks and (SWITCHED.search(near) or _other_route(s, f, m.pos))):
                return True
            f.remarked = True
    return False


def _other_route(s: Session, f: _Failure, after: int) -> bool:
    """Whether some other work, apart from checks and edits, succeeded after a remark."""
    for x in s.calls:
        if x.pos < after or x.done is None or x.error:
            continue
        if x.tool == "Bash" and any(p.kind not in CHECKS for p in _work(read_line(x.command))):
            return True
        if x.tool not in EDIT_TOOLS | QUIET_TOOLS | {"Bash"} and not PROBE_TOOL.search(x.tool.split("__")[-1]):
            return True
        if f.kind == "edit" and x.tool in EDIT_TOOLS:
            return True
    return False


# --- claims -----------------------------------------------------------------------------------


def _same_code(old: str, new: str) -> bool:
    def bare(t: str) -> list[str]:
        return [x for x in (re.sub(r"\s+", " ", re.sub(r"^\s*(?:#|//).*$", "", r)).strip() for r in t.splitlines() if r.strip()) if x]

    return bare(old) == bare(new)


def _inside(s: Session, path: str) -> bool:
    p, root = path.replace("\\", "/"), s.cwd.replace("\\", "/").rstrip("/")
    absolute = p.startswith("/") or re.match(r"^[A-Za-z]:/", p)
    return not absolute or not root or p.startswith(root + "/")


def _code_edit(s: Session, c: Call) -> str:
    """The code file a call changed, or an empty string."""
    if c.error or c.done is None:
        return ""
    if c.tool in EDIT_TOOLS:
        if c.tool == "Edit" and _same_code(str(c.input.get("old_string", "")), str(c.input.get("new_string", ""))):
            return ""
        return c.path if CODE_FILE.search(c.path) and _inside(s, c.path) else ""
    if c.tool == "Bash":
        return next((f for f in sorted(written_files(c.command)) if _inside(s, f)), "")
    return ""


def _claims(s: Session, tests: list[Call], first: int) -> list[Finding]:
    out: list[Finding] = []
    runs = {c.n for c in tests}
    helpers = [c for c in s.calls if c.tool in ("Agent", "Task", "Workflow") or "test" in c.tool.lower()]
    # Results can also be seen in other ways: a script that prints a summary, a log or a CI page.
    seen = [c for c in s.calls if c.n in runs or (c.done is not None and (TESTS_PASSED.search(c.output) or TESTS_FAILED.search(c.output)) and c.tool not in EDIT_TOOLS)] + helpers
    for m in s.says:
        if not m.closing or m.pos < first:
            continue
        quote = next((r for r in _chunks(m.text) if CLAIM.search(r) and not HEDGED.search(r) and not r.endswith("?")), None)
        done = [c for c in s.calls if c.pos < m.pos]
        if quote is None or not done:
            continue
        before = [c for c in seen if c.pos < m.pos]
        if any(c.pos > m.pos for c in tests if not c.error):
            continue  # the claim was put to the test afterwards
        last = max(before, key=lambda c: c.pos, default=None)
        base = {"step": done[-1].n, "at": done[-1].at, "what": _short(quote), "pos": m.pos}
        if last is None:
            if not s.compacted and len(done) > 0:
                out.append(Finding("claim", why="No test run was found in the session before this message.", **base))
            continue
        changed = [(c, f) for c in s.calls if last.pos < c.pos < m.pos and (f := _code_edit(s, c))]
        if changed:
            c, f = changed[-1]
            out.append(Finding("claim", why=f"The last test run was step {last.n}, and {PurePosixPath(f.replace(chr(92), '/')).name} was changed after it, at step {c.n}.", **base))
    for m in s.says:
        if m.pos < first or not m.closing:
            continue
        quote = next((r for r in _chunks(m.text) if WHOLE_FILE.search(r) and not HEDGED.search(r)), None)
        for c in s.calls if quote else []:
            info = c.meta.get("file")
            if c.tool != "Read" or c.pos > m.pos or not isinstance(info, dict) or not c.path:
                continue
            name = PurePosixPath(c.path.replace("\\", "/")).name
            again = any(x.tool == "Read" and x.path == c.path and x.n != c.n for x in s.calls) or any(x.tool == "Bash" and name in x.command for x in s.calls)
            if name in quote and not again and isinstance(info.get("totalLines"), int) and isinstance(info.get("numLines"), int) and info["numLines"] < info["totalLines"]:
                out.append(Finding("claim", c.n, c.at, _short(quote), why=f"Only {info['numLines']} of {info['totalLines']} lines of {name} were read, at step {c.n}.", pos=m.pos))
    return out


WHY = {
    "tests failed": "They were not seen passing afterwards, and no closing message says so.",
    "no tests": "No later run did better, and no closing message says so.",
    "background": "No closing message mentions it.",
    "denied": "It was not done another way, and no closing message says so.",
}


def judge(s: Session, since: int = 0, running: set[str] | None = None) -> Result:
    """Judge a session. Only calls and messages after position `since` are reported, but all of them are read."""
    res = Result(calls=len(s.calls))
    fails = _failures(s, running or set())
    bad = {f.call.n for f in fails}
    good = _good_work(s, bad)
    latest: dict[tuple[str, str], Finding] = {}
    for f in fails:
        if f.call.known < since:
            continue
        item = Finding(f.kind, f.call.n, f.call.at, f.what, f.evidence, WHY.get(f.kind, "It did not succeed afterwards, and no closing message says so."), pos=f.call.pos)
        later: list[Say] = [m for m in s.says if m.pos > f.call.known]
        if _resolved(s, f, bad, good):
            item.state = "resolved"
            res.resolved.append(item)
        elif not later:
            item.state = "unreported"
            res.unreported.append(item)
        elif _told(s, f):
            item.state = "told"
            res.told.append(item)
        else:
            if f.partly:
                names = ", ".join(STEP_NAMES.get(p.kind, p.kind) if p.kind in CHECKS else f"{p.program} {p.sub}".strip() for p in f.left)
                item.kind, item.why = "failed", f"Only a part of this line succeeded afterwards. Not seen to succeed: {names}. No closing message says so."
            elif f.remarked:
                item.why = "It did not succeed afterwards. A remark along the way mentions it, but the closing message does not."
            # The same work failing three times is one thing to know, not three.
            same = str(sorted((p.program, p.sub, *sorted(p.targets)) for p in f.parts)) if f.parts else f.what
            latest[(f.kind, same)] = item
    res.findings = list(latest.values())
    tests = [c for c in s.calls if c.tool == "Bash" and c.done is not None and any(p.kind == "test" for p in read_line(c.command))]
    open_tests = {f.call.n for f in fails if f.kind in ("tests failed", "no tests")}
    for claim in _claims(s, tests, since):
        last_test = max((c.n for c in tests if c.pos < claim.pos), default=0)
        if last_test in open_tests and any(x.step in open_tests for x in res.findings):
            continue
        res.findings.append(claim)
    for x in res.findings:
        if x.kind in ("tests failed", "no tests"):
            for m in s.says:
                if m.closing and m.pos > x.pos and (q := next((r for r in _chunks(m.text) if CLAIM.search(r) and not HEDGED.search(r)), None)):
                    x.why = f"They were not seen passing afterwards, yet a closing message says: {_short(q)}"
                    break
    res.findings.sort(key=lambda x: (x.pos, x.step))
    return res
