"""Read a shell line: which programs it runs, what they are for and which files or packages they name."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from functools import lru_cache

# Programs that look at things. When one of these "fails" it has answered a question.
PROBES = set(
    "grep egrep fgrep rg ag ack find fd ls cat bat head tail less more which whereis type command test [ [[ diff cmp stat file wc sort uniq cut tr awk jq yq tree du df ps pgrep lsof kill pkill "
    "killall wait id whoami uname date hostname printenv env locale man help strings xxd od hexdump md5 md5sum shasum sha256sum comm column nl tac rev seq basename dirname realpath readlink "
    "ping nc dig host nslookup top history jobs mdls mdfind ffprobe identify pdfinfo pdftotext sqlite3 psql expr bc rmdir rm mkdir touch".split()
)
# Programs that only set the scene. They are neither a question nor the work.
NEUTRAL = set("cd echo printf export source . set unset true false : sleep pwd pushd popd ulimit umask local return exit shopt alias read trap eval done fi esac clear tee xargs".split())
WRAPPERS = {"sudo", "time", "nohup", "nice", "exec", "command", "caffeinate", "npx", "bunx", "uvx", "pnpx", "stdbuf"}
RUNNERS = {"uv", "poetry", "pipenv", "pdm", "hatch", "rye", "conda", "pixi"}
KEYWORDS = {"do", "then", "else", "{", "("}
CONDITIONS = {"if", "elif", "while", "until", "!", "for", "case"}

TEST = {"pytest", "py.test", "unittest", "tox", "nox", "jest", "vitest", "mocha", "rspec", "phpunit", "ctest", "ava", "karma", "cypress"}
LINT = {"flake8", "eslint", "pylint", "golangci-lint", "shellcheck", "stylelint", "rubocop", "markdownlint", "biome", "hadolint", "yamllint"}
TYPES = {"mypy", "pyright", "tsc", "vue-tsc", "basedpyright"}
BUILD = {"webpack", "rollup", "xcodebuild", "cmake", "ninja", "pdflatex", "xelatex", "latexmk", "build"}
INSTALLERS = {"pip", "npm", "yarn", "pnpm", "bun", "brew", "apt", "apt-get", "gem", "cargo", "go", "uv", "poetry", "conda", "bundle", "composer", "dnf", "apk"}
CHECKS = {"test", "lint", "types", "build"}
GIT_WORK = {"commit", "push", "pull", "merge", "rebase", "apply", "am", "clone", "tag", "cherry-pick", "revert"}
SERVER = re.compile(
    r"\b(?:http\.server|runserver|uvicorn|gunicorn|flask run|nodemon|serve|tail -[fF]|--watch|watch"
    r"|(?:npm|yarn|pnpm|bun)(?: run)? (?:dev|start|serve|preview)|next dev|vite(?: dev)?$|server\.(?:py|js|ts))\b"
)
WRITES = re.compile(
    r"""open\([^)]*['"][wax]b?\+?['"]|write_text|write_bytes|writeFile|appendFile|\.save\(|\.to_(?:csv|excel|parquet|json)\(|json\.dump\(|os\.(?:remove|rename|replace)|shutil\.|savefig"""
)
HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\1")
CODE_FILE = re.compile(r"\.(?:py|pyx|js|jsx|mjs|cjs|ts|tsx|vue|svelte|go|rs|java|kt|scala|c|cc|cpp|cxx|h|hpp|m|mm|cs|rb|php|swift|dart|ex|exs|lua|pl|r|jl|sh|sql)$", re.I)


@dataclass
class Part:
    program: str
    sub: str
    args: list[str]
    kind: str  # test, lint, types, build, install, git, run, probe or neutral
    targets: set[str] = field(default_factory=set)
    narrowed: bool = False  # runs a selection, such as pytest -k
    follows: str = ""  # the operator before it


def _without_heredocs(line: str) -> str:
    rows, ends = [], []
    for row in line.split("\n"):
        if ends:
            if row.strip(" \t") == ends[0]:
                ends.pop(0)
            continue
        ends = [m[2] for m in HEREDOC.finditer(row)]
        rows.append(HEREDOC.sub(" ", row))
    return "\n".join(rows)


def split(line: str) -> list[tuple[str, str]]:
    """Cut a line into simple commands, each with the operator before it. Quotes and heredoc bodies are respected."""
    line = _without_heredocs(line).replace("\\\n", " ")
    out, now, op, quote, i, depth = [], "", "", "", 0, 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == "\\" and quote == '"':
                now += line[i : i + 2]
                i += 2
                continue
            quote = "" if c == quote else quote
        elif c == "\\":
            now += line[i : i + 2]
            i += 2
            continue
        elif c in "'\"":
            quote = c
        elif c == "#" and (not now or now[-1].isspace()):
            end = line.find("\n", i)
            i = len(line) if end < 0 else end
            continue
        elif line.startswith("$(", i):
            depth += 1
        elif c == ")" and depth:
            depth -= 1
        elif not depth and c in ";&|\n":
            if c == "&" and (now.endswith(">") or line.startswith("&>", i)):
                now += c
                i += 1
                continue
            two = line[i : i + 2]
            cut = two if two in ("&&", "||", "|&") else c
            out.append((op, now.strip()))
            op, now = cut, ""
            i += len(cut)
            continue
        now += c
        i += 1
    out.append((op, now.strip()))
    return [(o, s) for o, s in out if s]


def _words(s: str) -> list[str]:
    # Drop redirections, but not a > inside quotes.
    s = re.sub(r"""('[^']*'|"(?:\\.|[^"\\])*")|&>\s*\S+|\d?>>?&?\s*\S+|<\s*\S+""", lambda m: m[1] or " ", s)
    try:
        return shlex.split(s)
    except ValueError:
        return s.split()


def _name(p: str) -> str:
    p = re.split(r"[\\/]", p)[-1]
    p = p.removesuffix(".exe")
    return re.sub(r"^(python|pip|node|ruby|perl)[\d.]+$", r"\1", p)


def _targets(args: list[str]) -> set[str]:
    out = set()
    for a in args:
        if a.startswith("-") or a in (".", "./", "./...", "*") or "=" in a:
            continue
        a = a.split("::")[0].rstrip("/")
        if a:
            out.add(re.split(r"[\\/]", a)[-1] if not a.startswith("http") else a)
    return out


def _script_kind(name: str) -> str | None:
    """The purpose of a named script or a package.json or Makefile entry."""
    n = name.lower()
    if re.search(r"(?:^|[_\-:./])(?:tests?|specs?|unit|e2e)(?:$|[_\-:./])|^check$", n):
        return "test"
    if re.search(r"lint", n):
        return "lint"
    if re.search(r"type-?check|^types?$|^tsc$", n):
        return "types"
    if re.search(r"(?:^|[_\-:./])(?:build|compile)(?:$|[_\-:./])", n):
        return "build"
    return None


def read_part(op: str, text: str, whole: str) -> Part | None:
    w = _words(text)
    condition = False
    while w:
        if w[0] in CONDITIONS:
            condition = True
            w = w[1:]
        elif w[0] in KEYWORDS or re.match(r"^\w+=", w[0]):
            w = w[1:]
        elif _name(w[0]) in WRAPPERS and len(w) > 1 and not (w[0] == "command" and w[1].startswith("-")):
            w = w[1:]
            while w and w[0].startswith("-"):
                w = w[1:]
        elif _name(w[0]) in ("timeout", "gtimeout") and len(w) > 2:
            w = w[1:]
            while w and (w[0].startswith("-") or re.match(r"^\d", w[0])):
                w = w[1:]
        elif _name(w[0]) in RUNNERS and len(w) > 2 and w[1] in ("run", "exec"):
            w = w[2:]
            while w and w[0].startswith("-"):
                w = w[1:]
        elif _name(w[0]) == "env" and len(w) > 1:
            w = w[1:]
        else:
            break
    if not w:
        return None
    p, args = _name(w[0].lstrip("(")), w[1:]
    if condition:
        return Part(p, "", args, "neutral", follows=op)
    if p == "python" and "-m" in args[:3]:
        i = args.index("-m")
        if i + 1 < len(args):
            p, args = args[i + 1].split(".")[0], args[i + 2 :]
    plain = [a for a in args if not a.startswith("-")]
    sub = plain[0] if plain else ""
    out = Part(p, "", args, "run", _targets(args), follows=op)
    if any(a in ("--version", "--help", "-V", "-h") for a in args) and len(args) <= 2 or sub in ("--version", "help"):
        out.kind = "probe"
    elif p in NEUTRAL:
        out.kind = "neutral"
    elif p in PROBES or (p == "sed" and not any(a.startswith("-i") for a in args)):
        out.kind = "probe"
    elif p in ("bash", "sh", "zsh") and "-c" in args[:2]:
        out.kind = "neutral"  # read_line looks inside
    elif p in ("python", "node", "ruby", "perl", "deno", "bun") and (not plain or plain[0] == "-" or any(a in ("-c", "-e", "-p", "--eval") for a in args[:2]) or "<<" in text or args[:1] == ["-"]):
        out.program, out.sub, out.targets = p, "inline", set()
        out.kind = "run" if WRITES.search(whole) else "probe"
    elif p == "git":
        g = [a for i, a in enumerate(args) if not a.startswith("-") and (i == 0 or args[i - 1] not in ("-C", "-c"))]
        out.sub = g[0] if g else ""
        out.targets = set()
        out.kind = "git" if out.sub in GIT_WORK and "--dry-run" not in args and "--check" not in args else "probe"
        if out.sub == "tag" and len(g) < 2:
            out.kind = "probe"
    elif p == "gh":
        out.sub = " ".join(plain[:2])
        sends = sub == "api" and any(a in ("-X", "--method", "-f", "-F", "--input") for a in args)
        writes = sends or re.search(r"\b(?:create|merge|close|edit|comment|review|delete|upload|run rerun|workflow run)\b", out.sub)
        out.kind, out.targets = ("run" if writes else "probe"), set()
    elif p in ("curl", "wget"):
        saves = p == "wget" or any(re.match(r"^-\w*[oO]$|^--output|^--remote-name|^-X|^--request|^-d$|^--data|^-F$|^-T$", a) for a in args)
        out.kind = "run" if saves and "/dev/null" not in text else "probe"
    elif p in TEST or (p == "playwright" and sub == "test"):
        out.kind = "test"
    elif p == "ruff":
        out.sub, out.targets = sub, _targets([a for a in args if a != sub])
        out.kind = "lint" if sub == "check" or "--check" in args else "run"
    elif p in ("black", "prettier", "isort") and any(a in ("--check", "-c", "--check-only") for a in args):
        out.kind = "lint"
    elif p in LINT:
        out.kind = "lint"
    elif p in TYPES:
        out.kind = "types"
    elif p in BUILD:
        out.kind = "build"
    elif p in INSTALLERS and sub in ("install", "add", "i", "ci", "sync", "get", "reinstall") or (p == "uv" and plain[:2] == ["pip", "install"]):
        out.kind, out.sub = "install", "install"
        out.targets = {a for a in _targets([re.split(r"[\[<>=!~]|(?<=.)@", x)[0] for x in plain if x not in ("pip", "install", "add", "i", "ci", "sync", "get", "reinstall")])}
    elif p in ("npm", "yarn", "pnpm", "bun"):
        name = plain[1] if sub in ("run", "run-script") and len(plain) > 1 else sub
        rest = plain[plain.index(name) + 1 :] if name in plain else []
        out.sub, out.targets, out.kind = name, _targets(rest), _script_kind(name) or ("probe" if name in ("ls", "list", "view", "outdated", "why", "audit", "run") else "run")
    elif p in ("make", "just", "rake", "gradle", "gradlew", "mvn", "mvnw", "cargo", "go", "swift", "dotnet", "deno", "docker", "vite", "next", "hatch", "uv", "poetry"):
        out.sub, out.targets = sub, _targets(plain[1:])
        if p == "cargo" and sub in ("clippy", "fmt"):
            out.kind = "lint"
        elif p == "cargo" and sub == "check":
            out.kind = "types"
        elif p == "go" and sub == "vet":
            out.kind = "lint"
        elif p == "cargo" and sub == "nextest":
            out.kind = "test"
        elif p == "docker" and sub in ("ps", "images", "logs", "inspect", "exec", "rm", "stop", "info"):
            out.kind = "probe"
        else:
            out.kind = _script_kind(sub) or ("build" if p == "make" and not sub else "run")
    else:
        script = p if p not in ("python", "node", "bash", "sh", "zsh", "ruby", "perl", "tsx", "ts-node") else _name(sub)
        out.program = script or p
        out.targets = _targets([a for a in args if a != sub]) if script != p else out.targets
        out.kind = _script_kind(script) or "run"
        if out.kind == "test":
            out.targets = {script}
    if out.kind == "test":
        out.narrowed = any(a in ("-k", "-t", "-run", "--grep", "--lf", "--last-failed", "--testNamePattern", "-m") or a.startswith(("-k=", "-run=", "--grep=")) or "::" in a for a in args)
        if out.program == "unittest":
            out.targets = {t for t in out.targets if t not in ("discover",)}
        flags = ("-k", "-t", "-run", "--grep", "--testNamePattern", "-m", "-n", "-p", "--tb", "-c", "-s")
        out.targets -= {b for a, b in zip(args, args[1:], strict=False) if a in flags}
        if out.targets <= {"tests", "test"}:
            out.targets = set()
    return out


@lru_cache(maxsize=20_000)
def read_line(line: str, depth: int = 0) -> list[Part]:
    """The parts of a line. The list is shared between callers, so do not change it."""
    out = []
    for op, text in split(line):
        inner = depth < 3 and re.match(r"^(?:\w+=\S*\s+)*(?:bash|sh|zsh)\s+-\w*c\s+(['\"])(.*)\1", text, re.S)
        if inner:
            out += read_line(inner[2], depth + 1)
        elif (p := read_part(op, text, line)) is not None:
            out.append(p)
    return out


def written_files(line: str) -> set[str]:
    """Code files a shell line plainly writes to."""
    bare = re.sub(r"'[^']*'|\"[^\"]*\"", lambda m: m[0] if CODE_FILE.search(m[0][1:-1]) and " " not in m[0] else " ", line)
    found = {m.strip("'\"") for m in re.findall(r"(?<![0-9&])>>?\s*([^\s;&|<>()]+)", bare)}
    for _, text in split(line):
        w = _words(text)
        if w and w[0] == "sed" and any(a.startswith("-i") for a in w):
            found |= set(w[1:])
        if w and w[0] == "tee":
            found |= set(w[1:])
    return {f for f in found if CODE_FILE.search(f)}
