"""Which tests a commit holds, and which of them a test runner's JUnit report shows.

Reads the reports of pytest, vitest, jest-junit (with addFileAttribute), Playwright, gotestsum and cargo-nextest.
What cannot be listed or told apart is named, never guessed."""
import ast
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from xml.etree import ElementTree

from .change import ASSERTS
from .code import closing, is_code, kind_of, language, mask
from .paths import CHECK_SCRIPT, category

MANIFESTS = ("go.mod", "Cargo.toml")
# A file named as a test, in a language whose tests are not listed here.
NAMED = re.compile(r"^(test|spec)[_.-]|[_.-](test|spec)s?\.|Tests?\.|^tests?\.", re.I)


@dataclass(frozen=True)
class Test:
    """One test: how it is named to a person, what to look it up by, and what its report rows have to match."""
    path: str
    name: str
    key: str
    place: str
    pattern: str = ""
    at: int = 0  # where the test starts in the file

    @property
    def id(self):
        return f"{self.path} :: {self.name}"


@dataclass(frozen=True)
class Case:
    """One row of a report. `statuses` holds more than one when the runner tried again."""
    place: str
    name: str
    file: str
    host: str
    statuses: tuple


class Listing:
    def __init__(self):
        self.found, self.unread = {}, []

    @property
    def tests(self):
        return list(self.found)

    def add(self, test):
        # A second test of the same name can hide the first, so each has to show up.
        name, key, count = test.name, test.key, 1
        while test.id in self.found:
            count += 1
            # In JavaScript both run, under one title. Neither can be told apart in the report.
            test = replace(test, name=f"{name} ({count})", key=key if language(test.path) == "js" else f"{key} ({count})")
        self.found[test.id] = test


class Unreadable(Exception):
    """A test that cannot be named without running the file."""


def wanted(path):
    """True for a file that a listing has to see."""
    name = path.rsplit("/", 1)[-1]
    return category(path) == "test" or language(path) == "rust" or name in MANIFESTS or bool(NAMED.search(name))


def listing(files, judge_globs):
    """Every test in these files, {path: text}. The manifests that name Go modules and Rust crates belong in it.

    The scripts that run the tests, which judge_globs name, may be called test-something without being tests."""
    result = Listing()
    readers = {"python": _python, "js": _js, "go": _go, "rust": _rust}
    for path, text in sorted(files.items()):
        lang, name = language(path), path.rsplit("/", 1)[-1]
        if lang == "other":
            if is_code(path, text) and category(path, judge_globs) in ("test", "source") and (
                    NAMED.search(name) or category(path) == "test" and re.search(ASSERTS, text)):
                result.unread.append(path)
            continue
        script = CHECK_SCRIPT.match(path) and kind_of(path, text, judge_globs) == "test"
        if lang != "rust" and category(path) != "test" and not script:
            continue
        try:
            tests = list(readers[lang](path, text, files))
        except (Unreadable, SyntaxError):
            result.unread.append(path)
            continue
        if script and not tests:
            # It checks something, but no runner can report it by name.
            result.unread.append(path)
        for test in tests:
            result.add(test)
    return result


def _manifest(path, files, name, pattern):
    """(folder, first match of the pattern) of the nearest manifest above a path that has one."""
    folder = os.path.dirname(path)
    while True:
        match = re.search(pattern, files.get(os.path.join(folder, name), ""), re.M)
        if match:
            return folder, match[1]
        if not folder:
            raise Unreadable(path)
        folder = os.path.dirname(folder)


# Python: pytest names the module by its dotted path, then the classes.

def _last(node):
    """The last name in `a.b.c` or `a.b.c(...)`."""
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _members(node, classes, seen=()):
    """What a class holds, with what it inherits from classes of the same file and does not replace."""
    own = {n.name for n in node.body if hasattr(n, "name")}
    for base in map(_last, node.bases):
        if base in classes and base not in seen:
            yield from (n for n in _members(classes[base], classes, (*seen, node.name)) if getattr(n, "name", "") not in own)
    yield from node.body


def _python(path, text, files):
    module = path.rsplit(".", 1)[0].replace("/", ".")
    classes = {}
    starts = [0]
    for line in text.split("\n"):
        starts.append(starts[-1] + len(line) + 1)

    def walk(body, around):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("test") and not any(_last(d) == "fixture" for d in node.decorator_list):
                    yield Test(path, ".".join([*around, node.name]), node.name, ".".join([module, *around]),
                               at=starts[node.lineno - 1])
            elif isinstance(node, ast.ClassDef):
                classes[node.name] = node
                if node.name.startswith("Test") or node.bases:
                    yield from walk(_members(node, classes), [*around, node.name])
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute) and node.value.attr == "TestCase":
                # Hypothesis turns a state machine into a test this way.
                name = _last(node.targets[0])
                yield Test(path, f"{name}.runTest", "runTest", f"{module}.{name}", at=starts[node.lineno - 1])
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.ExceptHandler)):
                for part in ("body", "handlers", "orelse", "finalbody"):
                    yield from walk(getattr(node, part, []), around)

    yield from walk(ast.parse(text).body, [])


# JavaScript and TypeScript: the titles of the groups around a test, then its own.

_CALL = re.compile(r"(?<![.\w$])(it|test|describe|suite)((?:\s*\.\s*\w+)*)\s*(?=\()")
_RENAMED = re.compile(r"=\s*(?:it|test)(?:\s*\.\s*\w+)*\s*(?:[;,)]|$)", re.M)
_PLAIN = {"only", "skip", "todo", "concurrent", "sequential", "shuffle", "fails", "failing", "fixme", "fail", "serial",
          "parallel", "describe", "each", "for", "skipIf", "runIf", "prop"}
_TITLE = re.compile(r"\s*(?:'((?:\\.|[^'\\\n])*)'|\"((?:\\.|[^\"\\\n])*)\"|`((?:\\.|[^`\\])*)`)\s*(?=[,)])", re.S)
_FILLED = re.compile(r"\$\{[^}]*\}|%[sdifjoOp#$]|\$[A-Za-z_#][\w.]*")
_MORE = re.compile(r"\s*\(")


def _plain(text):
    """A title with the marks that runners put between groups, and all runs of blanks, made one blank."""
    return " ".join(re.sub(r"\s[>›]\s", " ", text).split())


def _title(text, at):
    """The title given as the first argument of the call that opens at `at`, or None when it is not written out."""
    match = _TITLE.match(text, at + 1)
    if not match:
        return None
    quoted = next(part for part in match.groups() if part is not None)
    return re.sub(r"\\(.)", lambda m: " " if m[1] in "nrt" else m[1], quoted, flags=re.S)


def _js_calls(text, masked):
    """(start, end, whether it is a group, title, whether a table fills the title) of each group and test."""
    for match in _CALL.finditer(masked):
        modifiers = set(re.findall(r"\w+", match[2]))
        if modifiers - _PLAIN:
            continue
        opening, end = match.end(), closing(masked, match.end(), "()")
        # it.each(table)(title, ...): the title is in the last pair of brackets.
        while after := _MORE.match(masked, end):
            opening, end = after.end() - 1, closing(masked, after.end() - 1, "()")
        yield (match.start(), end, match[1] in ("describe", "suite") or "describe" in modifiers, _title(text, opening),
               bool(modifiers & {"each", "for"}))


def _js(path, text, files):
    masked = mask(text, "js")
    if _RENAMED.search(masked):
        raise Unreadable(path)
    calls = list(_js_calls(text, masked))
    groups, tests = [c for c in calls if c[2]], [c for c in calls if not c[2]]
    for start, _, _, title, table in tests:
        # test.skip() and the like inside a test's body are not tests.
        if any(a < start < b for a, b, *_ in tests):
            continue
        if title is None:
            raise Unreadable(path)
        parts = [*((t, many) for a, b, _, t, many in groups if a < start < b), (title, table)]
        shown = [_plain(t) if t is not None else "*" for t, _ in parts]
        if any(t is None or _FILLED.search(t) and (many or "${" in t) for t, many in parts):
            pattern = r"\s".join(".*" if t is None else ".*".join(map(re.escape, _FILLED.split(_plain(t)))) for t, _ in parts)
            yield Test(path, " > ".join(shown), "", path, pattern, start)
        else:
            yield Test(path, " > ".join(shown), " ".join(shown), path, at=start)


# Go: the package's import path, then the function.

_GO_TEST = re.compile(r"^func\s+((?:Test|Fuzz)\w*)\s*\(\s*\w+\s+\*\s*testing\.[TF]\b", re.M)


def _go(path, text, files):
    names = list(_GO_TEST.finditer(mask(text, "go")))
    if names:
        top, module = _manifest(path, files, "go.mod", r"^module\s+\"?([^\s\"]+)")
        inner = os.path.relpath(os.path.dirname(path) or ".", top or ".")
        place = module if inner == "." else f"{module}/{inner}"
        yield from (Test(path, m[1], m[1], place, at=m.start()) for m in names)


# Rust: the crate and binary, then the modules and the function.

_MARK = re.compile(r"#\[\s*((?:\w+\s*::\s*)*(?:\w*test\w*|quickcheck))\b(?=\s*[(\]])")
_MARKED = re.compile(r"[^\]]*\](?:\s*#\[[^\]]*\])*\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)")
_MODULE = re.compile(r"\bmod\s+(\w+)\s*\{")
_KNOWN = ("test", "rstest", "test_case", "quickcheck")


def _rust(path, text, files):
    masked = mask(text, "rust")
    names = {}
    for mark in _MARK.finditer(masked):
        function = _MARKED.match(masked, mark.end())
        if not function or mark[1].split("::")[-1].strip() not in _KNOWN:
            raise Unreadable(path)
        names[function.start(1)] = function[1]
    if not names:
        return
    top, crate = _manifest(path, files, "Cargo.toml", r"^\[package\][^\[]*?^name\s*=\s*\"([^\"]+)\"")
    modules = [(m.start(), closing(masked, m.end() - 1), m[1]) for m in _MODULE.finditer(masked)]
    place, outer = _binary(os.path.relpath(path, top or "."), crate, top, files)
    for at, name in names.items():
        inner = [m for start, end, m in modules if start < at < end]
        yield Test(path, "::".join([*inner, name]), "::".join([*outer, *inner, name]), place, at=at)


def _binary(path, crate, top, files):
    """(the crate or binary a file is compiled into, its module path there). A `*` stands for any binary."""
    parts = path.removesuffix(".rs").split("/")
    if parts[:2] == ["src", "bin"] and len(parts) > 2:
        return f"{crate}::bin/{parts[2]}", [p for p in parts[3:] if p != "main"]
    if parts[0] == "tests" and len(parts) > 1:
        own = len(parts) == 2 or os.path.join(top, "tests", parts[1], "main.rs") in files
        inner = parts[2:] if own else parts[1:]
        return f"{crate}::{parts[1]}" if own else f"{crate}::*", [p for p in inner if p not in ("main", "mod")]
    return f"{crate}::*", [p for p in parts[1:] if p not in ("lib", "main", "mod")]


# The report.

def cases(text):
    """The rows of a JUnit report. Raises ValueError when it is not one."""
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("a report with its own entities")
    try:
        top = ElementTree.fromstring(text.encode())
    except ElementTree.ParseError as error:
        raise ValueError(str(error)) from error
    if top.tag not in ("testsuites", "testsuite"):
        raise ValueError(f"starts with <{top.tag}>")
    found = []
    for suite in top.iter("testsuite"):
        for row in suite.findall("testcase"):
            marks = {child.tag for child in row}
            last = ("error" if "error" in marks else "failed" if "failure" in marks
                    else "skipped" if "skipped" in marks else "passed")
            again = bool(marks & {"flakyFailure", "flakyError"})
            found.append(Case(row.get("classname", ""), row.get("name", ""), row.get("file", ""),
                              suite.get("hostname", ""), ("failed", last) if again else (last,)))
    return found


class _Index:
    """The listed tests, by what their report rows are called."""

    def __init__(self, tests, root):
        self.root, self.filled, self.named = root, [], defaultdict(list)
        for test in tests:
            if test.pattern:
                self.filled.append(test)
            else:
                self.named[language(test.path), test.key].append(test)

    def matching(self, case):
        """The tests a row can belong to. More than one means that the report does not tell them apart."""
        for found in (self.python(case), self.go(case), self.rust(case), self.js(case)):
            if found:
                return found
        return []

    def python(self, case):
        tests = self.named["python", case.name.split("[")[0]]
        # pytest started in a subfolder leaves the folders above it out, but never the module or the classes.
        return [t for t in tests if t.place == case.place] or [
            t for t in tests if t.place.endswith(f".{case.place}") and case.place.count(".") >= t.name.count(".")]

    def go(self, case):
        return [t for t in self.named["go", case.name.split("/")[0]] if t.place == case.place]

    def rust(self, case):
        parts = case.name.split("::")
        # A test with several cases adds each case's name to its own.
        for end in range(len(parts), 0, -1):
            found = [t for t in self.named["rust", "::".join(parts[:end])] if t.place == case.place or (
                t.place.endswith("::*") and f"{case.place}::".startswith(t.place[:-1]))]
            if found:
                return found
        return []

    def js(self, case):
        place = case.file or case.place
        place = os.path.relpath(place, self.root) if os.path.isabs(place) else os.path.normpath(place)
        titles = {_plain(case.name)} | ({_plain(f"{case.place} {case.name}")} if case.file else set())
        # A title written out in full goes before one with parts filled in.
        for tests in ([t for title in titles for t in self.named["js", title]],
                      [t for t in self.filled if any(re.fullmatch(t.pattern, title) for title in titles)]):
            found = [t for t in tests if t.path == place] or [t for t in tests if t.path.endswith(f"/{place}")]
            if found:
                return found
        return []


def compare(listed, rows, root):
    """([{test, statuses}] for each listed test with a row, [{kind, id}] for rows that cannot be counted)."""
    index = _Index(listed.found.values(), root)
    problems, tries = [], defaultdict(list)
    for (place, name, file, _), times in Counter((c.place, c.name, c.file, c.host) for c in rows).items():
        if times > 1:
            problems.append({"kind": "repeated test", "id": f"{file or place} :: {name}"})
    for case in rows:
        found = index.matching(case)
        if len(found) > 1:
            problems.append({"kind": "ambiguous test", "id": f"{case.name}: " + " or ".join(sorted(t.id for t in found))})
        elif found:
            tries[found[0].id].append(case.statuses)
    results = []
    for test, each in tries.items():
        # A test with several cases is as good as its worst one.
        last = min((statuses[-1] for statuses in each), key=("error", "failed", "skipped", "passed").index)
        results.append({"test": test, "statuses": ["failed", last] if any(len(s) > 1 for s in each) else [last]})
    return results, problems


def unmatched(listed, rows, root):
    """The rows that belong to no listed test."""
    index = _Index(listed.found.values(), root)
    return [case for case in rows if not index.matching(case)]
