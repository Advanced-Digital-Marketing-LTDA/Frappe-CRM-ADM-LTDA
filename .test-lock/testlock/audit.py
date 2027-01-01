"""The audit of the tests that already exist, so that no bad test gets locked. It reads them and changes none.

Every test ends as bad, needing a citation, kept by the owner, clean or not judged. Bad tests and tests that could not
be judged make the audit fail."""
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import breaks, inventory
from .breaks import CannotJudge, Copy
from .catalog import RULES, Violation
from .change import CITE, existing, existing_unit, frame, product_blocks
from .code import Unit, is_code, kind_of, language, split, units
from .repo import AROUND, CONFIG, LIST, RULE_ID, SETTINGS_FILE, Repo, command_files, digest, git, opened_in, read, show
from .review import review

STATES = ("bad", "needs a citation", "kept", "clean", "not judged")
# The fix that a rule usually asks for. The model review names its own.
FIX = {21: "merge", 31: "delete"}


@dataclass(frozen=True)
class Finding:
    path: str
    test: str
    rule: int
    reason: str
    fix: str

    def __str__(self):
        return f"#{self.rule} ({RULES[self.rule][0]}): {self.reason} Fix: {self.fix}."


@dataclass
class Report:
    """`states` is {(path, test): state}. `files` are the files that could not be judged, {path: reason}."""
    states: dict = field(default_factory=dict)
    findings: list = field(default_factory=list)
    reasons: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    digests: dict = field(default_factory=dict)

    @property
    def passed(self):
        return not self.files and not {"bad", "not judged"} & set(self.states.values())

    def text(self):
        count = Counter(self.states.values())
        lines = []
        for (path, test), state in sorted(self.states.items()):
            if state == "clean":
                continue
            lines.append(f"{state.upper()}: {path} :: {test}")
            if state in ("bad", "kept"):
                lines += [f"  {f}" for f in self.findings if (f.path, f.test) == (path, test)]
            if state in ("not judged", "kept") and (path, test) in self.reasons:
                lines.append(f"  {self.reasons[path, test]}.")
        lines += [f"NOT JUDGED: {path}\n  {why}." for path, why in sorted(self.files.items())]
        total = ", ".join(f"{count[s]} {s}" for s in STATES)
        return "\n".join([*lines, f"test-lock audit of {len(self.states)} tests: {total}. Files not judged: {len(self.files)}."])


class Source:
    """The tracked files of a repository as they are in its working tree, sorted into tests and product code."""

    def __init__(self, root, globs=(), overlay=None, proving=()):
        self.root, self.globs, self.proving = root, tuple(globs), tuple(proving)
        paths = [p for p in git(root, "ls-files", "-z").split("\0") if p and not os.path.islink(os.path.join(root, p))]
        texts = {**{p: read(root, p) for p in paths}, **(overlay or {})}
        self.texts = {p: t for p, t in texts.items() if t is not None}
        self.listed = inventory.listing(
            {p: t for p, t in self.texts.items() if inventory.wanted(p) or kind_of(p, t, self.globs) == "test"}, self.globs)
        # `held` decides how tests run or are judged, so it is never broken. `proving` only runs after the tests.
        self.product, self.closed, self.held = {}, [], []
        for path, text in self.texts.items():
            if kind_of(path, text) != "source" or not is_code(path, text) or path.startswith(".test-lock/"):
                continue
            if path not in self.proving and kind_of(path, text, self.globs) != "source":
                self.held.append(path)
                continue
            try:
                if language(path) == "other" or "\ufffd" in text:
                    raise SyntaxError(path)
                breaks.functions(path, text)
                self.product[path] = text
            except SyntaxError:
                self.closed.append(path)
        self.tests = {t.id: t for t in self.listed.found.values()}
        self.units = {i: unit for i, t in self.tests.items() if (unit := self.unit(t))}

    def unit(self, test):
        """The test's own code, or None when it cannot be told apart from the rest of its file."""
        text = self.texts[test.path]
        around = [u for u in units(test.path, text) if u.start <= test.at < u.end]
        if around:
            return min(around, key=lambda u: u.end - u.start)
        if test.key.startswith("runTest"):
            # A Hypothesis state machine: the class is the test, and its steps are generated.
            line = text[test.at:].split("\n", 1)[0]
            named = re.search(r"=\s*(?:\w+\.)*(\w+)\.TestCase\b", line)
            for node in ast.walk(ast.parse(text)):
                if named and isinstance(node, ast.ClassDef) and node.name == named[1]:
                    return Unit(test.name, test.at, test.at + len(line), ast.get_source_segment(text, node), True)
        return None

    def unbroken(self, test):
        """The files whose breaks nobody saw: those that cannot be read, and the held ones that the test's file names."""
        words = set(re.findall(r"[\w-]+", self.texts[test.path]))
        return self.closed + [p for p in self.held if p.rsplit("/", 1)[-1].split(".")[0] in words]

    def packages(self):
        """The first name of each Python module of this repository."""
        return {p.removeprefix("src/").removeprefix("lib/").split("/")[0].removesuffix(".py") for p in self.product if p.endswith(".py")}

    def named_in(self, text):
        """{path: the functions of that file, whole, which this text names}."""
        words, found = set(re.findall(r"[\w$]+", text)), {}
        for path, code in self.product.items():
            parts = []
            for function, end in breaks.extents(path, code):
                if function.name in words and len(function.name) > 2:
                    start = code.rfind("\n", 0, max(code.rfind(function.name, 0, function.at), 0)) + 1
                    parts.append(code[start:end].strip("\n"))
            if parts:
                found[path] = "\n\n".join(dict.fromkeys(parts))
        return found


class Cache:
    """Results kept under Claude's own protected folder, each by what it was worked out from."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def get(self, key, work):
        path = self.folder / f"{digest(key)}.json"
        if not path.exists():
            path.write_text(json.dumps(work()))
        return json.loads(path.read_text())


def tool_digest():
    """What the audit itself is, so that a new version works everything out again."""
    return digest("".join(p.read_text() for p in sorted(Path(__file__).parent.glob("*.py"))))


def narrower(source, command):
    """A step that takes the test files nobody needs any more out of a copy, which makes its runs shorter.

    A file goes only when no kept file and no command names it, and stays out only when the rest still passes."""
    gone, stopped = set(), []

    def stem(path):
        return path.rsplit("/", 1)[-1].split(".")[0]

    def narrow(copy, left):
        holding = {t.path for t in source.tests.values()}
        needed = {source.tests[i].path for i in left}
        idle = {p for p in holding - needed if language(p) in ("python", "js") and kind_of(p, source.texts[p], source.globs) == "test"}
        while used := {p for p in idle if stem(p) in command or any(
                re.search(rf"\b{re.escape(stem(p))}\b", text) for q, text in source.texts.items() if q not in idle and q != p)}:
            idle -= used
        if stopped or not idle - gone:
            return
        for path in idle - gone:
            copy.put(path, None)
        statuses, _, _, _ = copy.run()
        if any(statuses.get(i) != "passed" for i in left):
            for path in idle:
                copy.put(path, source.texts[path])
            stopped.append(True)
            return
        gone.update(idle)

    return narrow


def run_tests(source, command, junit):
    """{statuses, problems, caught, reached, breakable, unusable, made} for the repository's tests."""
    copy = Copy(source.root, command, junit, source.product, source.listed)
    try:
        statuses, problems, code, output = copy.run()
        if not statuses:
            raise CannotJudge(f"the test command left no report of any test (exit code {code}): {output[-600:].strip()}")
        if code and not {"failed", "error"} & set(statuses.values()):
            raise CannotJudge(f"the test command fails before anything is broken (exit code {code}): {output[-600:].strip()}")
        if not source.product:
            raise CannotJudge("there is no product code that the audit can break")
        passing = [i for i, status in statuses.items() if status == "passed"]
        outcome = breaks.trial(copy, passing, narrower(source, command))
        return {"statuses": statuses, "problems": problems, "caught": sorted(outcome.caught),
                "reached": sorted(outcome.reached), "breakable": sorted(outcome.breakable),
                "unusable": list(outcome.unusable), "made": outcome.made}
    finally:
        copy.close()


def unclear(test, problems):
    """True when the report has a row that could belong to this test or to another."""
    return any(p["kind"] == "ambiguous test" and re.search(rf"(?:: | or ){re.escape(test)}(?: or |$)", p["id"]) for p in problems)


def judge_run(test, ran, closed):
    """((rule, why) or None, why it cannot be judged or None) for one test, by what its runs showed."""
    status = ran["statuses"].get(test)
    if unclear(test, ran["problems"]):
        return None, "the test report does not tell it apart from another test"
    if status is None:
        return (14, "The test command never runs it."), None
    if status == "skipped":
        return (11, "The test command skips it."), None
    if status != "passed":
        return None, "it fails before anything is broken"
    if test in ran["caught"]:
        return None, None
    if test in ran["breakable"]:
        return (20, f"It runs product code and fails on none of the {ran['made']} breaks made there, except when the code crashes."), None
    if test in ran["reached"]:
        return None, "the code it runs holds no value that the audit can break"
    if ran["unusable"]:
        return None, "some functions stop every test when they are broken, so nothing shows whether it notices"
    if closed:
        return None, f"it fails on no break, and the audit cannot break {closed[0]}"
    return (20, "It passes even when every function of the product code crashes."), None


def audit(source, command, junit, rule_ids, kept, cache, ask=None):
    """The report on every test of the repository."""
    if not junit:
        raise CannotJudge("name the JUnit reports that the test command writes with --junit")
    report = Report()
    key = json.dumps([tool_digest(), command, junit, source.globs, source.proving, breaks.contents(source.root)], sort_keys=True)
    try:
        ran, broken = cache.get(key, lambda: run_tests(source, command, junit)), None
    except CannotJudge as error:
        ran, broken = None, str(error)
    blocks, own = product_blocks(source.product), source.packages()
    by_file = {}
    for i, test in source.tests.items():
        by_file.setdefault(test.path, []).append(i)

    def read_file(path):
        """(what the model found, why there is no answer)."""
        named = {source.tests[i].name: source.units[i].text for i in by_file[path] if i in source.units}
        text = source.texts[path]
        shown = split(path, text)[1] if kind_of(path, text, source.globs) == "source" else text
        product, extra = source.named_in(shown), {"ask": ask} if ask else {}
        try:
            return cache.get(json.dumps([tool_digest(), path, shown, sorted(named), product]),
                             lambda: review(path, shown, named, product, **extra)) if named else [], None
        except CannotJudge as error:
            return [], str(error)

    with ThreadPoolExecutor(4) as pool:
        answers = dict(zip(by_file, pool.map(read_file, by_file)))
    for path, ids in by_file.items():
        for i in ids:
            _judge_test(report, source, source.tests[i], (ran, broken), answers[path], rule_ids, blocks, own)
        outside = frame(path, source.texts[path]) if kind_of(path, source.texts[path], source.globs) == "test" else ""
        for rule, what in existing(path, outside, blocks, own):
            _add(report, path, AROUND, rule, f"The code around the tests {what}", outside)
    for path in source.listed.unread:
        report.files[path] = "the audit cannot list its tests"
    if broken and not source.tests:
        # No test is there to carry the reason.
        report.files[command] = broken
    for problem in (ran or {}).get("problems", []):
        report.files[problem["id"]] = f"the test report has a problem: {problem['kind']}"
    _keep(report, source, kept)
    return report


def _add(report, path, test, rule, reason, text, fix=None):
    report.findings.append(Finding(path, test, rule, reason, fix or FIX.get(rule, "rewrite")))
    report.states[path, test] = "bad"
    report.digests[path, test] = digest(text)


def _judge_test(report, source, test, ran, answer, rule_ids, blocks, own):
    where, unit = (test.path, test.name), source.units.get(test.id)
    if not unit:
        report.states[where], report.reasons[where] = "not judged", "its code cannot be told apart from the rest of the file"
        return
    cited = CITE.findall(unit.text)
    report.digests[where] = digest(unit.text)
    report.states[where] = "clean" if cited and set(cited) <= set(rule_ids) else "needs a citation"
    (results, broken), (found, unread) = ran, answer
    seen = [(rule, f"It {what}", None) for rule, what in existing_unit(test.path, unit, blocks, own)]
    seen += [(f["rule"], f"{f['reason'].strip()} Line: `{' '.join(f['quote'].split())}`.", f["fix"]) for f in found if f["test"] == test.name]
    shown, why = judge_run(test.id, results, source.unbroken(test)) if results else (None, broken)
    seen += [(*shown, None)] if shown else []
    # One finding for each rule. The last one says most: what the runs showed, then the model, then the patterns.
    for rule, reason, fix in {s[0]: s for s in seen}.values():
        _add(report, *where, rule, reason, unit.text, fix)
    why = why or unread
    if why:
        report.reasons[where] = why
        if not seen:
            report.states[where] = "not judged"


def _keep(report, source, kept):
    """Mark what the owner keeps. A keep ends when the test, or the file it was given for, changes."""
    named = {path for path, _ in report.states} | set(report.files)
    whole = {p for p in named if p in source.texts and kept.get(p) == digest(source.texts[p])}
    for (path, test), state in report.states.items():
        held = kept.get(f"{path} :: {test}")
        if state in ("bad", "not judged") and (path in whole or held and held == report.digests.get((path, test))):
            report.states[path, test] = "kept"
    report.files = {p: why for p, why in report.files.items() if p not in whole}


def keep_digest(root, entry):
    """The digest a keep is held to, for `path` or `path :: test`. None when there is no such file or test."""
    path, _, name = entry.partition(" :: ")
    full = os.path.realpath(os.path.join(root, path))
    if not full.startswith(os.path.realpath(root) + os.sep) or not os.path.isfile(full):
        return None
    if not name:
        return digest(read(root, path))
    source = Source(root)
    if name == AROUND:
        return digest(frame(path, source.texts[path])) if path in source.texts else None
    unit = source.units.get(entry)
    return digest(unit.text) if unit else None


def rules_of(root):
    """The approved rules as the working tree has them."""
    folder = Path(root, ".test-lock/rules")
    return {i for p in sorted(folder.glob("**/*.md")) for i in RULE_ID.findall(p.read_text())}


def proving(config, tracked):
    """The files that the mutation command runs and the test command does not."""
    return set(command_files({"mutation_command": config.get("mutation_command", "")}, tracked)) - set(
        command_files({"test_command": config["test_command"]}, tracked))


def settings_for(args, root):
    """(test command, reports, judge globs, proving files), from the command line or the repository's config."""
    config = json.loads(read(root, CONFIG) or "{}")
    command = args.test or config.get("test_command")
    if not command:
        raise CannotJudge("name the command that runs every test with --test")
    tracked = {p for p in git(root, "ls-files", "-z").split("\0") if p}
    config = {**config, "test_command": command, "mutation_command": getattr(args, "mutation", None) or config.get("mutation_command", "")}
    judge = [*(args.judge or config.get("judge_globs", [])), *command_files(config, tracked)]
    return command, args.junit or config.get("junit", []), judge, sorted(proving(config, tracked))


def judge(args, root, state, kept, ask=None):
    """The audit for a command line. Whatever stops it as a whole is a reason to refuse, never a pass."""
    command, junit, globs, after = settings_for(args, root)
    return audit(Source(root, globs, proving=after), command, junit, rules_of(root), kept, Cache(Path(state, "audit")), ask)


def main(args, state, kept):
    root = git(os.path.abspath(args.repo), "rev-parse", "--show-toplevel").strip()
    if args.relock:
        Path(root, SETTINGS_FILE).write_text(Repo(root).relocked())
        return 0
    try:
        if args.open:
            check_owner(root)
        report = judge(args, root, state, kept.get(root, {}))
    except CannotJudge as error:
        print(f"test-lock audit: not judged: {error}.", file=sys.stderr)
        return 1
    print(report.text())
    if args.open:
        return open_list(root, report)
    return 0 if report.passed else 1


def gate(args, root, state, kept):
    """True when the repository may be locked: it already is, or the audit found no bad test and judged every one."""
    if any(show(root, ref, CONFIG) for ref in (args.base, f"origin/{args.base}")):
        return True
    try:
        report = judge(args, root, state, kept.get(root, {}))
    except CannotJudge as error:
        print(f"test-lock: not installed. The audit could not judge the tests: {error}.", file=sys.stderr)
        return False
    print(report.text(), file=sys.stderr)
    if not report.passed:
        print("test-lock: not installed. Fix each bad test, or have the owner write `keep test-lock: <path> :: <test>`.", file=sys.stderr)
    return report.passed


# Fixing bad tests in a repository that is already locked.

def check_owner(root):
    """The list opens locked tests, so a person starts it, on the base branch as it is on GitHub."""
    if not sys.stdin.isatty():
        raise CannotJudge("`audit --open` is for the owner, in their own terminal")
    if not os.path.isfile(os.path.join(root, CONFIG)):
        raise CannotJudge("this repository is not locked, so its tests can be fixed as they are")
    base = f"origin/{json.loads(read(root, CONFIG))['base_branch']}"
    git(root, "fetch", "-q", "origin")
    if git(root, "status", "--porcelain").strip() or git(root, "rev-parse", "HEAD^{tree}") != git(root, "rev-parse", f"{base}^{{tree}}"):
        raise CannotJudge(f"check out {base} with a clean tree first")


def listed_tests(report):
    """The bad tests as the list holds them."""
    rows = []
    for (path, test), state in sorted(report.states.items()):
        if state == "bad":
            found = [f for f in report.findings if (f.path, f.test) == (path, test)]
            fixes = {f.fix for f in found}
            rows.append({"path": path, "test": test, "digest": report.digests[path, test], "rules": sorted({f.rule for f in found}),
                         "fix": next(f for f in ("delete", "merge", "rewrite") if f in fixes)})
    return rows


def unlocked(settings, paths):
    """The settings without the deny and sandbox rules of these paths."""
    data = json.loads(settings)
    data["permissions"]["deny"] = [r for r in data["permissions"]["deny"] if r not in {f"Edit(/{p})" for p in paths}]
    files = data["sandbox"]["filesystem"]
    files["denyWrite"] = [r for r in files["denyWrite"] if r not in {f"./{p}" for p in paths}]
    return json.dumps(data, indent=2) + "\n"


def open_list(root, report):
    """Open a pull request that lists the bad tests and lifts the lock on their files. Merging it is the approval."""
    rows = listed_tests(report)
    if not rows:
        print("test-lock: there is no bad test to open.", file=sys.stderr)
        return 0
    text = json.dumps({"tests": rows}, indent=2) + "\n"
    base = json.loads(read(root, CONFIG))["base_branch"]
    branch = f"test-lock/open-{digest(text)[:8]}"
    with tempfile.TemporaryDirectory() as box:
        tree = os.path.join(box, "tree")
        git(root, "worktree", "add", "-q", "--detach", tree, f"origin/{base}")
        try:
            Path(tree, LIST).write_text(text)
            settings = Path(tree, SETTINGS_FILE)
            settings.write_text(unlocked(settings.read_text(), opened_in(rows, lambda p: read(tree, p))))
            git(tree, "add", LIST, SETTINGS_FILE)
            git(tree, "commit", "-q", "--no-verify", "-m", "Open the bad tests for fixing")
            # The hook refuses every change to the lock. The owner decides on this one by merging it.
            git(tree, "push", "-q", "--no-verify", "origin", f"HEAD:refs/heads/{branch}")
        finally:
            git(root, "worktree", "remove", "--force", tree)
    body = "\n".join(["Merging this lets later pull requests change only these tests:", "",
                      *(f"- `{r['path']} :: {r['test']}`: {r['fix']} ({', '.join(f'#{n}' for n in r['rules'])})" for r in rows)])
    return subprocess.run(["gh", "pr", "create", "--draft", "--base", base, "--head", branch, "--title",
                           "Open the bad tests for fixing", "--body", body], cwd=root).returncode


def rewrites(root, base, argv=breaks.plain):
    """Violations for each opened file where the new tests miss a break that the old ones caught."""
    repo = Repo(root, base=base)
    changed = [p for p, was in repo.opened.items() if repo.now(p) != was.text]
    return [v for path in changed for v in _compare(root, repo, path, argv)]


def _compare(root, repo, path, argv):
    was, config = repo.opened[path], repo.config
    due, proves = {text for text, fix, _ in was.tests if fix != "delete"}, proving(config, repo.tracked(repo.base))
    old, new = (Source(root, repo.judge_globs, {path: text}, proves) for text in (was.text, repo.now(path)))
    standing, current = ({u.text for i, u in s.units.items() if s.tests[i].path == path} for s in (old, new))
    before = [i for i, u in old.units.items() if old.tests[i].path == path and u.text in due - current]
    after = [i for i, u in new.units.items() if new.tests[i].path == path and u.text not in standing]
    if not before:
        return []
    copies = []
    try:
        for source, tests in ((old, before), (new, after)):
            copy = Copy(root, config["test_command"], config.get("junit", []), source.product, source.listed,
                        {path: source.texts.get(path)}, argv)
            copies.append(copy)
            statuses = copy.run()[0]
            if failing := [i for i in tests if statuses.get(i) != "passed"]:
                return [Violation(12, path, f"the old and the new tests cannot be compared, as {failing[0]} does not pass.")]
            narrower(source, config["test_command"])(copy, set(tests))
        slipped = breaks.missed(*copies, before, after)
    finally:
        for copy in copies:
            copy.close()
    lines = [f"{b.path}:{old.product[b.path].count(chr(10), 0, b.start) + 1} ({b.kind} {b.text.strip()})" for b in slipped]
    return [Violation(12, path, f"the new tests miss breaks that the old ones caught: {'; '.join(lines[:20])}.")] if lines else []
