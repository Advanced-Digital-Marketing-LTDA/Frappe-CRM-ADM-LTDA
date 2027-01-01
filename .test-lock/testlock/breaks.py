"""Breaks made in product code, to see which tests notice. Python, JavaScript, TypeScript, Go and Rust."""
import ast
import contextlib
import hashlib
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import inventory
from .code import closing, language, mask, test_regions
from .evidence import matching
from .repo import git


@dataclass(frozen=True)
class Break:
    """One edit to one file. `kind` is crash, empty, true or swap."""
    path: str
    start: int
    end: int
    text: str
    kind: str
    function: str = ""

    @property
    def id(self):
        return f"{self.path}:{self.start}:{self.kind}:{self.text.strip()}"


@dataclass(frozen=True)
class Function:
    """`at` is where its code starts. `prefix` and `suffix` go around a statement put there."""
    name: str
    at: int
    prefix: str = ""
    suffix: str = " "
    empty: str = ""
    true: str = ""
    expression: bool = False


CRASH = {"python": 'raise RuntimeError("test-lock")', "js": 'if (true) { throw new Error("test-lock"); }',
         "go": 'if true { panic("test-lock") }', "rust": 'if true { panic!("test-lock"); }'}


def _python(text, masked):
    lines = text.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = node.body
        documented = isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)
        first = body[1] if documented and len(body) > 1 else body[0]
        number = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))]) - 1
        column = len(lines[number].encode()[:first.col_offset].decode())
        alone = not lines[number][:column].strip()
        # __init__ may only return None, so a value there breaks the runner's work and not the behavior.
        true = "" if node.name == "__init__" else "return True"
        yield Function(node.name, starts[number] + (0 if alone else column), lines[number][:column] if alone else "",
                       "\n" if alone else "; ", "return None", true)


_JS_NAMED = re.compile(
    r"\bfunction\b\s*\*?\s*(?P<f>[\w$]*)\s*(?:<[^>()]*>)?\s*(?=\()|"
    r"(?:(?<=[;{},\n])|^)[ \t]*(?:(?:public|private|protected|static|async|override|get|set)\s+)*\*?(?P<m>[\w$#]+)\s*(?:<[^>()]*>)?(?=\()", re.M)
_JS_WORDS = {"if", "for", "while", "switch", "catch", "return", "function", "with", "super", "await", "new", "typeof"}
_JS_BODY = re.compile(r"\s*(?::[^{};=]*?)?\{")
_JS_ARROW = re.compile(r"=>\s*")
_JS_TYPE = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?type\b|^\s*(?:readonly\s+)?[\w$]+\??\s*:\s*\([^()]*\)\s*$")

# What follows `=>` in the type of a function, which holds no code.
_JS_RESULT = re.compile(r"(?:void|string|number|boolean|unknown|any|never|Promise\s*<)(?![\w$.(]|\s+0)")


def _js(text, masked):
    for m in _JS_NAMED.finditer(masked):
        name = m["f"] or m["m"] or ""
        body = _JS_BODY.match(masked, closing(masked, m.end(), "()"))
        if name in _JS_WORDS or not body:
            continue
        built = name == "constructor"
        yield Function(name, body.end(), " ", " ", "" if built else "if (true) { return undefined; }",
                       "" if built else "if (true) { return true; }")
    for m in _JS_ARROW.finditer(masked):
        before = masked[masked.rfind("\n", 0, m.start()) + 1:m.start()]
        if _JS_TYPE.search(before) or _JS_RESULT.match(masked, m.end()):
            continue
        # The name stands close by. A minified file is one long line.
        named = re.search(r"([\w$]+)\s*[=:]\s*(?:async\s*)?(?:<[^>()]*>\s*)?\(?[^()]*\)?[^()=]*$", before[-200:])
        name = named[1] if named else "a function"
        if masked[m.end():m.end() + 1] == "{":
            yield Function(name, m.end() + 1, " ", " ", "if (true) { return undefined; }", "if (true) { return true; }")
        else:
            yield Function(name, m.end(), empty="void 0 &&", true="true ||", expression=True)


def _apart(text):
    """The parts between the commas that no bracket holds."""
    parts, depth = [""], 0
    for c in text:
        depth += (c in "([{") - (c in ")]}")
        if c == "," and not depth:
            parts.append("")
        else:
            parts[-1] += c
    return [p.strip() for p in parts if p.strip()]


def _go_empty(results):
    if not results:
        return "if true { return }"
    parts = _apart(results[1:-1]) if results.startswith("(") else [results]
    if results.startswith("(") and any(re.match(r"\w+\s+\S", p) and p.split()[0] not in ("chan", "func", "map") for p in parts):
        return "if true { return }"
    return f"if true {{ return {', '.join(f'*new({p})' for p in parts)} }}"


def _go(text, masked):
    for m in re.finditer(r"^func\s+(?:\([^)]*\)\s*)?(\w+)\s*(?:\[[^\]]*\])?(?=\()", masked, re.M):
        after = closing(masked, m.end(), "()")
        at = after
        while brace := re.compile(r"[^{\n]*?(\b(?:interface|struct)\s*)?\{").match(masked, at):
            if not brace[1]:
                break
            at = closing(masked, brace.end() - 1)
        if not brace or m[1] in ("main", "init"):
            continue
        results = text[after:brace.end() - 1].strip()
        yield Function(m[1], brace.end(), " ", "; ", _go_empty(results), "if true { return true }" if results == "bool" else "")


_RUST_DEFAULT = re.compile(r"(?:bool|char|String|[iu](?:8|16|32|64|128|size)|f32|f64|&(?:'static )?str|\(\)|(?:Option|Vec|HashMap|HashSet|BTreeMap|BTreeSet)<.*>)\s*",
                           re.S)


def _rust(text, masked):
    for m in re.finditer(r"(\bconst\s+(?:unsafe\s+)?)?\bfn\s+(\w+)\s*", masked):
        at = m.end()
        if masked[at:at + 1] == "<":
            at = closing(masked.replace("->", "  "), at, "<>")
        after = closing(masked, masked.find("(", at), "()")
        head = re.compile(r"[^{;]*\{").match(masked, after)
        if not head:
            continue
        result = re.split(r"\bwhere\b", text[after:head.end() - 1])[0].strip().removeprefix("->").strip()
        value = "" if m[1] or result and not _RUST_DEFAULT.fullmatch(result) else "Default::default()" if result else " "
        yield Function(m[2], head.end(), " ", " ", f"if true {{ return {value.strip()}; }}" if value else "",
                       "if true { return true; }" if result == "bool" else "")


_READERS = {"python": _python, "js": _js, "go": _go, "rust": _rust}


def functions(path, text):
    """The product functions of a file. Raises SyntaxError when a Python file cannot be read."""
    lang = language(path)
    if lang not in _READERS:
        return []
    tests = test_regions(path, text)
    return [f for f in _READERS[lang](text, mask(text, lang)) if not any(a <= f.at < b for a, b in tests)]


def _at(path, function, statement, kind):
    if function.expression:
        text = '(() => { throw new Error("test-lock"); })() ||' if kind == "crash" else statement
        return Break(path, function.at, function.at, f"{text} ", kind, function.name)
    return Break(path, function.at, function.at, f"{function.prefix}{statement}{function.suffix}", kind, function.name)


def crashes(path, text):
    """One break for each function, which stops it at its first line."""
    lang = language(path)
    return [_at(path, f, CRASH[lang], "crash") for f in functions(path, text)]


def hollows(path, text, kind):
    """One break for each function, which returns nothing (`empty`) or `true` in place of its work."""
    return [_at(path, f, getattr(f, kind), kind) for f in functions(path, text) if getattr(f, kind)]


_SWAPS = {"===": "!==", "!==": "===", "==": "!=", "!=": "==", "<=": ">", ">=": "<", "<": ">=", ">": "<=", "+": "-", "-": "+",
          "*": "+", "/": "*", "&&": "||", "||": "&&", "and": "or", "or": "and", "not in": "in", "is not": "is", "not": "",
          "true": "false", "false": "true", "True": "False", "False": "True"}
_TOKEN = re.compile(
    r"(?<=[\w)\]}'\"` ] )(?P<op>===|!==|==|!=|<=|>=|&&|\|\||[<>+\-*/])(?= )|"
    r"\b(?P<word>not in|is not|and|or|not|true|false|True|False)\b|(?<![\w.])(?P<number>\d+)(?![\w.])")


def swaps(path, text):
    """One break for each operator, truth value and whole number of the product code."""
    lang = language(path)
    if lang not in _READERS:
        return []
    masked, tests, found = mask(text, lang), test_regions(path, text), []
    for m in _TOKEN.finditer(masked):
        if any(a <= m.start() < b for a, b in tests) or m["word"] and lang != "python" and m[0] not in ("true", "false"):
            continue
        if m["word"] and lang == "python" and m[0] in ("true", "false"):
            continue
        new = str(int(m[0]) + 1) if m["number"] else _SWAPS[m[0]]
        found.append(Break(path, m.start(), m.end(), new, "swap"))
    return found


def broken(text, breaks):
    """The file's text with all of these breaks in it."""
    for b in sorted(breaks, key=lambda b: (b.start, b.end), reverse=True):
        text = text[:b.start] + b.text + text[b.end:]
    return text


class CannotJudge(Exception):
    """The audit has no way to tell, so it says so and fails."""


# The breaks of operators and numbers are spread over this many runs of the tests.
ROUNDS = 12
# Folders that hold other checkouts of the repository, not part of it.
OTHER_CHECKOUTS = (".git", ".claude/worktrees")


def left_out(root):
    """Which names of a folder stay out of a copy: other checkouts, and a submodule's link to the original's history."""
    entries = [e.split("\t", 1) for e in git(root, "ls-files", "-s", "-z").split("\0") if e]
    submodules = tuple(f"{path}{os.sep}" for mode, path in entries if mode.startswith("160000"))

    def names_out(folder, names):
        inside = {n: os.path.relpath(os.path.join(folder, n), root) for n in names}
        return {n for n, path in inside.items() if path in OTHER_CHECKOUTS or n == ".git" and path.startswith(submodules)}

    return names_out


def _held(top, names_out, walked):
    """Every path of a file or folder that a copy holds. A folder in `walked` is done already."""
    if not os.path.isdir(top):
        yield top
    for folder, folders, files in os.walk(top):
        if folder in walked:
            folders.clear()
            continue
        walked.add(folder)
        out = names_out(folder, folders + files)
        links = [f for f in folders if os.path.islink(os.path.join(folder, f))]
        folders[:] = [f for f in folders if f not in out]
        yield folder
        yield from (os.path.join(folder, n) for n in [*files, *links] if n not in out)


def _digest(path, mode):
    """A digest of a link's target text or of a file's text. A file that the audit may not read is one its tests cannot
    read either."""
    if stat.S_ISLNK(mode):
        held = os.readlink(path).encode()
    elif stat.S_ISREG(mode):
        try:
            held = Path(path).read_bytes()
        except PermissionError:
            return "not readable"
    else:
        held = b""
    return hashlib.sha256(held).hexdigest()


def contents(root):
    """{path: digest} of everything that a copy holds, tracked by git or not, and of what its links lead to outside it."""
    names_out, found, walked, ahead = left_out(root), {}, set(), [root]
    inside = os.path.join(os.path.realpath(root), "")
    while ahead:
        for path in _held(ahead.pop(), names_out, walked):
            mode = os.lstat(path).st_mode
            found[os.path.relpath(path, root)] = f"{mode} {_digest(path, mode)}"
            target = os.path.realpath(path)
            if stat.S_ISLNK(mode) and os.path.exists(target) and not f"{target}{os.sep}".startswith(inside):
                ahead.append(target)
    return found


def plain(command, seconds):
    return ["sh", "-c", command]


class Copy:
    """A temporary copy of a repository whose tests run on broken code. The original is only read."""

    def __init__(self, root, command, junit, product, listed, overlay=None, argv=plain):
        """`product` is {path: text} of the code to break, `listed` the tests to look for in the reports and `overlay`
        {path: text or None} of files that differ from the original."""
        self.box = tempfile.TemporaryDirectory(prefix="test-lock-audit-")
        self.root = os.path.join(os.path.realpath(self.box.name), "repo")
        self.command, self.junit, self.product, self.listed, self.argv = command, junit, product, listed, argv
        self.seconds, self.runs, self.broken_now = None, 0, set()
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", root, self.root], check=True, capture_output=True)
        # Without a remote, nothing a test pushes can reach the original.
        git(self.root, "remote", "remove", "origin")
        entries = [e.split("\t", 1) for e in git(self.root, "ls-files", "-s", "-z").split("\0") if e]
        # A submodule is a folder here.
        for path in (p for mode, p in entries if not mode.startswith("160000")):
            os.remove(os.path.join(self.root, path))

        shutil.copytree(root, self.root, symlinks=True, dirs_exist_ok=True, ignore=left_out(root))
        for path, text in (overlay or {}).items():
            self.put(path, text)

    def close(self):
        self.box.cleanup()

    def put(self, path, text):
        target = Path(self.root, path)
        if text is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, newline="")

    def run(self, breaks=()):
        """({test: status}, what the reports leave open, exit code, end of the output) with these breaks in the code."""
        chosen = {}
        for b in breaks:
            chosen.setdefault(b.path, []).append(b)
        for path in self.broken_now - chosen.keys():
            self.put(path, self.product[path])
        for path, group in chosen.items():
            self.put(path, broken(self.product[path], group))
        self.broken_now = set(chosen)
        for path in matching(self.root, self.junit):
            os.remove(os.path.join(self.root, path))
        self.runs += 1
        started = time.monotonic()
        limit = None if self.seconds is None else 3 * self.seconds + 30
        code, output = self.execute(limit)
        if self.seconds is None:
            self.seconds = time.monotonic() - started
        print(f"test-lock: run {self.runs}, {len(breaks)} breaks, {time.monotonic() - started:.0f} seconds",
              file=sys.stderr, flush=True)
        rows, problems = [], []
        for path in matching(self.root, self.junit):
            try:
                rows += inventory.cases(Path(self.root, path).read_text(errors="replace"))
            except ValueError:
                problems.append({"kind": "unreadable test report", "id": path})
        results, more = inventory.compare(self.listed, rows, self.root)
        problems += more + [{"kind": "test missing from the files", "id": f"{c.file or c.place} :: {c.name}"}
                            for c in inventory.unmatched(self.listed, rows, self.root)]
        return {r["test"]: r["statuses"][-1] for r in results}, problems, code, output

    def execute(self, limit):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        with tempfile.TemporaryFile("w+", errors="replace") as log:
            # Its own process group, so that nothing it started outlives it.
            with subprocess.Popen(self.argv(self.command, limit), cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.STDOUT, start_new_session=True) as process:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(limit)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                code = process.wait()
            log.seek(0)
            return code, log.read()[-4000:]

    def reactions(self, breaks, tests, bad=("failed",)):
        """(the tests that end in one of `bad` with all these breaks in place, the breaks that stop a test from
        being reported at all). A run that loses tests is split until each lost test is reported or one break is left."""
        if not breaks or not tests:
            return set(), []
        statuses, _, _, _ = self.run(breaks)
        failed = {t for t in tests if statuses.get(t) in bad}
        lost = set(tests) - statuses.keys()
        if not lost:
            return failed, []
        if len(breaks) == 1:
            return failed, list(breaks)
        unusable, middle = [], len(breaks) // 2
        for half in (breaks[:middle], breaks[middle:]):
            more, stopping = self.reactions(half, lost, bad)
            failed |= more
            unusable += stopping
        return failed, unusable


def rounds(product):
    """Every value break of these files, {path: text}, as groups that each go into one run."""
    spread = [[] for _ in range(ROUNDS)]
    for path, text in product.items():
        for number, b in enumerate(swaps(path, text)):
            spread[number % ROUNDS].append(b)
    kinds = [[b for path, text in product.items() for b in hollows(path, text, kind)] for kind in ("empty", "true")]
    return [group for group in (*kinds, *spread) if group]


@dataclass(frozen=True)
class Outcome:
    """`caught`: tests that failed on a broken value. `reached`: tests that notice when functions crash.
    `breakable`: those that run a function with a value the audit could break. `unusable`: breaks that stopped
    the runner. `made`: how many breaks were made."""
    caught: frozenset
    reached: frozenset
    breakable: frozenset
    unusable: tuple
    made: int


def trial(copy, tests, narrow=lambda copy, tests: None):
    """Break the code until each of these passing tests has failed, or every break has been made.

    `narrow` may take test files out of the copy that no remaining test needs."""
    crashing = [b for path, text in copy.product.items() for b in crashes(path, text)]
    reached, unusable = copy.reactions(crashing, set(tests), ("failed", "error"))
    if crashing and tests and not reached and len(unusable) < len(crashing):
        raise CannotJudge("no test noticed when every function crashed, so the tests run another copy of the code")
    stopping = {(b.path, b.function, b.start) for b in unusable}
    left, made, dead = set(tests), len(crashing), set()
    for group in rounds(copy.product):
        group = [b for b in group if (b.path, b.function, b.start) not in stopping]
        if not left:
            break
        narrow(copy, left)
        failed, wasted = copy.reactions(group, left)
        left -= failed
        made += len(group) - len(wasted)
        dead |= set(wasted)
    able = [b for path, text in copy.product.items() for b in _breakable(path, text, dead)
            if (b.path, b.function, b.start) not in stopping]
    breakable = copy.reactions(able, left & reached, ("failed", "error"))[0]
    return Outcome(frozenset(set(tests) - left), frozenset(reached), frozenset(breakable),
                   tuple(b.id for b in unusable), made)


def _breakable(path, text, dead):
    """The crash breaks of the functions that hold a value break which is not among the dead ones."""
    live = {b.start for b in [*hollows(path, text, "empty"), *hollows(path, text, "true"), *swaps(path, text)] if b not in dead}
    at = {f.at for f, end in extents(path, text) if any(f.at <= start <= end for start in live)}
    return [b for b in crashes(path, text) if b.start in at]


def reaching(copy, tests):
    """The functions, as crash breaks, that at least one of these tests runs."""
    def search(group):
        failed, unusable = copy.reactions(group, tests, ("failed", "error"))
        if not failed and not unusable:
            return []
        if len(group) == 1:
            return group
        middle = len(group) // 2
        return search(group[:middle]) + search(group[middle:])

    return search([b for path, text in copy.product.items() for b in crashes(path, text)])


def missed(old, new, before, after):
    """The breaks that the `before` tests catch in the old copy and the `after` tests miss in the new one.

    One break at a time, in the functions the old tests run."""
    places = [(b.path, b.start) for b in reaching(old, before)]
    slipped = []
    for path, text in old.product.items():
        starts = [at for p, at in places if p == path]
        spans = [(f.at, end) for f, end in extents(path, text) if f.at in starts]
        every = [*hollows(path, text, "empty"), *hollows(path, text, "true"), *swaps(path, text)]
        for b in every:
            if any(a <= b.start <= end for a, end in spans) and old.reactions([b], before)[0]:
                if not new.reactions([b], after)[0]:
                    slipped.append(b)
    return slipped


def extents(path, text):
    """(function, where it ends) for each product function: the last place that is still inside it."""
    lang, masked = language(path), mask(text, language(path))
    for f in functions(path, text):
        if lang == "python":
            line = masked.rfind("\n", 0, f.at) + 1
            indent = f.at + len(f.prefix) - line
            after = re.compile(rf"^[ \t]{{0,{max(indent - 1, 0)}}}\S", re.M).search(masked, masked.find("\n", f.at) + 1)
            yield f, after.start() if after else len(text)
        elif f.expression:
            yield f, masked.find("\n", f.at) if "\n" in masked[f.at:] else len(text)
        else:
            yield f, closing(masked, masked.rfind("{", 0, f.at))
