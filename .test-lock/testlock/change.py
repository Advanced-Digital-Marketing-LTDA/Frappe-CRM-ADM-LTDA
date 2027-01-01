"""Judging a set of file changes. Used by the hooks, the pre-push hook and GitHub."""
import json
import re
import tomllib
from collections import Counter
from dataclasses import dataclass

from .borrowed import added_findings, comments
from .catalog import Violation
from .code import is_code, kind_of, language, mask, split, test_headers, trimmed, units


@dataclass(frozen=True)
class Change:
    path: str
    old: str | None  # None: the file is new
    new: str | None  # None: the file is deleted

    def kind(self, judge_globs=()):
        """What the file was before the change, or what a new one is."""
        return kind_of(self.path, self.new if self.old is None else self.old, judge_globs)


SKIP = {
    "rust": r"#\[ignore\b",
    "python": r"\bpytest\.(mark\.)?(skip|xfail|importorskip)|\bunittest\.skip|\bskipTest\b",
    "js": r"\b(it|test|describe|suite)\.(skip|only|todo|fixme|failing|skipIf|runIf)\b|\b(xit|xtest|xdescribe|fit|fdescribe)\s*\(",
    "go": r"\bt\.Skip(f|Now)?\s*\(",
    "other": r"@Disabled\b|@Ignore\b|\bskip\b|\bxit\b|\bpending\b",
}
# (rule, pattern, what it is) checked on added test code.
ADDED_TEST = (
    (13, r"\bflaky\b|--reruns|\bretry\b|\bretries\b|except[^\n:]*:\s*pass\b|catch\s*(\([^)]*\))?\s*\{\s*\}|\.catch\(\s*\(\s*\)\s*=>\s*\{\s*\}\s*\)",
     "retries or swallows a failure."),
    (7, r"\bprop_assume!|\bassume\s*\(|\bfc\.pre\s*\(|\.prop_filter|\.filter_map\s*\(|\bprop_filter_map|\.filter\(lambda",
     "drops generated inputs."),
    (8, r"max_examples\s*=\s*([1-9]\d?)\b|numRuns\s*:\s*([1-9]\d?)\b|with_cases\(\s*(\d{1,2}|1\d\d|2[0-4]\d|25[0-5])\s*\)|\bcases\s*:\s*(\d{1,2}|1\d\d|2[0-4]\d|25[0-5])\b",
     "runs fewer cases than the library default."),
    (10, r"\bseed\s*[=:(]|\bseed_from_u64\s*\(\s*\d|\bfrom_seed\s*\(|\brng_seed\b|@seed\b|@example\s*\(|\bexamples\s*:|derandomize\s*=\s*True|\.with_seed\s*\(",
     "pins a seed or a chosen example."),
    (18, r"\bassert!\s*\(\s*true\s*[,)]|\bassert\s+True\b|expect\(\s*true\s*\)\.\w+\(\s*true\s*\)|assert(?:_eq!|Equal)?\s*\(\s*([\w.]+)\s*,\s*\1\s*[,)]|\bassert\s+([\w.]+)\s*==\s*\2\s*(,|$)",
     "can never fail."),
)
ADDED_PRODUCT = (
    (23, r"cfg!\s*\(\s*test\s*\)|cfg\(not\(test\)\)|PYTEST_CURRENT_TEST|JEST_WORKER_ID|VITEST\b|NODE_ENV\s*[!=]==?\s*['\"]test['\"]|['\"]pytest['\"]\s+in\s+sys\.modules|testing\.Testing\(\)",
     "behaves differently under test."),
    (24, r"\bdbg!\s*\(|\bdebugger\s*;|\bbreakpoint\s*\(\s*\)|\bpdb\.set_trace|\b\w+_(for_testing|for_tests|test_only)\b|\b__test(ing)?__\b|\bTEST_(HOOK|ONLY)\w*",
     "is a debug or test-only hook."),
)
ASSERTS = r"\bassert\w*|\bprop_assert\w*|\bexpect\s*\(|\bt\.(Error|Fatal|Fail)\w*|\bshould\b|\breturn\b[^;\n]*[=<>]="
EXACT = r"==|\b(prop_)?assert_eq!|\bassertEqual\b|\.to(Be|Equal|StrictEqual)\("
GENERATORS = r"@given|\bst\.\w+|\bfc\.(?!assert|property|check)\w+|\bany::<|\bprop_oneof|\bin\s+[\w(\[\d\-]"
MOCKS = re.compile(
    r"(?:\b(?:jest|vi)\.(?:mock|doMock)\s*\(\s*['\"]([.@~/][^'\"]*)['\"])|"
    r"(?:\b(?:mock\.patch|patch|monkeypatch\.setattr)\s*\(\s*['\"]([\w.]+)['\"])|"
    r"(\bmockall\b|#\[automock\]|\bmock!\s*\{|\bgomock\.)"
)
CITE = re.compile(r"\brule:\s*(R-[\w.-]+)")


def _added(old, new, lang, strings=False):
    """Code on lines that the new text has more often than the old, comments (and string contents) removed."""
    before = Counter(x.strip() for x in mask(old or "", lang, strings).split("\n"))
    after = Counter(x.strip() for x in mask(new or "", lang, strings).split("\n"))
    return "\n".join((after - before).elements())


def _lines(text):
    return [x.strip() for x in (text or "").split("\n") if x.strip()]


def _kept_in_order(old, new):
    remaining = iter(_lines(new))
    return all(line in remaining for line in _lines(old))


def _why(old, new, lang):
    """The most telling rule for an edit to existing test code."""
    if new is None or not new.strip():
        return 12
    added = _added(old, new, lang)
    if re.search(SKIP[lang], added):
        return 11
    count = lambda t: len(re.findall(ASSERTS, mask(t, lang)))
    if count(new) < count(old):
        return 1
    exact = lambda t: len(re.findall(EXACT, mask(t, lang)))
    if exact(new) < exact(old):
        return 4
    generators = lambda t: [x for x in _lines(t) if re.search(GENERATORS, x)]
    if generators(old) != generators(new):
        return 6
    digits = lambda t: re.sub(r"\d+(\.\d+)?", "N", "\n".join(_lines(t)))
    if digits(old) == digits(new):
        return 2
    return 3


def _test_config(path, text):
    """The parts of a mixed manifest that decide which tests run."""
    name = path.rsplit("/", 1)[-1]
    if text is None:
        return None
    if name == "package.json":
        data = json.loads(text)
        return ({k: v for k, v in data.get("scripts", {}).items() if "test" in k or "mutat" in k},
                data.get("jest"), data.get("vitest"), data.get("mocha"), data.get("ava"))
    if name == "Cargo.toml":
        data = tomllib.loads(text)
        targets = [t for key in ("lib", "test", "bin", "bench", "example")
                   for t in (data.get(key, []) if isinstance(data.get(key), list) else [data.get(key, {})])]
        # A test target's name and path say which file runs, so pointing it elsewhere drops its tests.
        return ([{k: t[k] for k in ("test", "doctest", "harness", "required-features") if k in t} for t in targets],
                [(t.get("name"), t.get("path")) for t in data.get("test", [])],
                data.get("package", {}).get("autotests"), data.get("profile", {}).get("test"))
    if name == "pyproject.toml":
        tool = tomllib.loads(text).get("tool", {})
        return {k: tool.get(k) for k in ("pytest", "coverage", "mutmut", "tox", "hatch", "ruff", "mypy", "pylint", "pyright")}
    if name == "setup.cfg":
        return re.findall(r"^\[(?:tool:pytest|coverage[^\]]*|mutmut)\][^\[]*", text, re.M)
    return None


def _new_test_text(path, added):
    patterns = ((11, SKIP[language(path)], "skips or narrows a run."), *ADDED_TEST)
    return [Violation(rule, path, f"new code {what}") for rule, pattern, what in patterns
            if re.search(pattern, added, re.M)]


def _new_unit(path, unit, rule_ids):
    lang = language(path)
    where = f"{path} :: {unit.name}"
    body = mask(unit.text, lang)
    found = []
    if not re.search(ASSERTS, body):
        found.append(Violation(18, where, "has no assertion."))
    if not unit.generated:
        found.append(Violation(21, where, "checks fixed examples instead of generated inputs."))
    cited = CITE.findall(unit.text)
    if not cited or not set(cited) <= set(rule_ids):
        found.append(Violation(16, where, "does not cite an approved rule."))
    if re.search(r"(?<!\w)return\s*(;|$)|\breturn\s+(Ok\(\(\)\)|None\b)", body, re.M):
        found.append(Violation(7, where, "returns early."))
    return found


# Two files that load the same things copy no logic.
_LOADS = re.compile(r"(?:import|from|use|extern|package|#include)\b|(?:export|pub)\s+(?:\*|\{|use\b)|.*\brequire\s*\(|"
                    r"[\w$]+(?:\s+as\s+[\w$]+)?,$")


def _windows(masked, size=4):
    lines = [x for x in _lines(masked) if len(x) > 8 and not _LOADS.match(x)]
    return {tuple(lines[i:i + size]) for i in range(len(lines) - size + 1)}


def product_blocks(sources):
    """sources: {path: text} of product code, for spotting tests that copy it."""
    found = set()
    for path, text in sources.items():
        found |= _windows(mask(split(path, text)[0], language(path)))
    return found


def _mocks(path, added, own_packages, where):
    for relative, dotted, framework in MOCKS.findall(added):
        if relative or framework or dotted.split(".")[0] in own_packages:
            return [Violation(19, where, "replaces code of this repository with a mock.")]
    return []


# A stored copy of the output, which the test compares with instead of a rule.
SNAPSHOT = re.compile(r"\btoMatch(?:Inline)?Snapshot\b|\btoMatchFileSnapshot\b|\btoHaveScreenshot\b|==\s*snapshot\b|"
                      r"\bassert_(?:\w+_)?snapshot!|\bcupaloy\.|\bsnaps\.Match")


_BLANK_LINES = re.compile(r"\A(?:[ \t]*\n)+")


def _around(path, text):
    """The parts of a file before, between and after its tests, as they are but for blank lines next to a test."""
    kept, at, text = [], 0, trimmed(text, language(path))
    for unit in sorted(units(path, text), key=lambda u: u.start):
        if unit.start >= at:
            kept.append(text[at:unit.start])
            # The `;` after a JavaScript test goes with the test.
            at = re.compile(r"[ \t]*;?").match(text, unit.end).end()
    return [part for part in (_BLANK_LINES.sub("", part).rstrip() for part in [*kept, text[at:]]) if part]


def frame(path, text):
    """What a file holds around its tests."""
    return "\n".join(_around(path, text))


def same_frame(path, old, new):
    """True when both hold the same around their tests. Only where one of them has a test are blank lines free."""
    mine, other = _around(path, old), _around(path, new)
    while mine and other:
        if len(mine[0]) > len(other[0]):
            mine, other = other, mine
        short, long = mine.pop(0), other.pop(0)
        rest = long[len(short):]
        if not long.startswith(short) or rest and not _BLANK_LINES.match(rest):
            return False
        if rest:
            other.insert(0, _BLANK_LINES.sub("", rest))
    return not mine and not other


def existing(path, text, blocks=frozenset(), own_packages=()):
    """(rule, what) that patterns find in test code as it stands: one test, or what is around the tests of a file."""
    lang = language(path)
    found = [(v.rule, v.detail.removeprefix("new code ")) for v in _new_test_text(path, mask(text, lang))]
    found += added_findings(path, lang, "", text, product=False)
    if SNAPSHOT.search(mask(text, lang)):
        found.append((5, "compares with a stored copy of the output."))
    if blocks & _windows(mask(text, lang)):
        found.append((17, "repeats a block of the product code."))
    found += [(v.rule, v.detail) for v in _mocks(path, mask(text, lang, "words"), own_packages, path)]
    return list(dict.fromkeys(found))


def existing_unit(path, unit, blocks=frozenset(), own_packages=()):
    """The same for one test, with what only holds for a whole test. Whether it checks anything is left to the breaks."""
    return existing(path, unit.text, blocks, own_packages) + [
        (v.rule, v.detail) for v in _new_unit(path, unit, ()) if v.rule in (7, 21)]


def only_cites(old, new, lang, rule_ids):
    """True when the new text is the old one with comments added that cite approved rules."""
    waiting = old.split("\n")
    for line, note in zip(new.split("\n"), comments(new, lang).split("\n")):
        if waiting and line == waiting[0]:
            waiting.pop(0)
        elif not (note and note == line.strip() and re.fullmatch(r"(?:#|//)\s*rule:\s*(R-[\w.-]+)", note)
                  and set(CITE.findall(note)) <= set(rule_ids)):
            return False
    return not waiting


_CITATION = re.compile(r"(?:#|//)\s*rule:\s*R-[\w.-]+")
# What these rules find can be a comment, so there a changed comment can be the fix.
IN_COMMENTS = {27, 28}


def substance(text, lang, remarks):
    """The code of a test without its citations, and without its other comments unless `remarks` is true."""
    kept = []
    for line, code in zip(text.split("\n"), mask(text, lang, strings=False).split("\n")):
        note = line[len(code.rstrip()):].strip()
        kept.append(line if remarks and not _CITATION.fullmatch(note) else code)
    return "\n".join(line.rstrip() for line in kept if line.strip())


@dataclass(frozen=True)
class Opened:
    """A locked test file that the owner opened for fixing. `text` is the file on the base branch, `tests` the
    (text, fix, remarks) of each listed test and `around` whether what is outside the tests may change too. `remarks`
    is true when what is wrong with the test can be in its comments."""
    text: str
    tests: tuple
    around: bool

    def standing(self, path, new):
        """The listed tests whose code is still in this version of the file, whatever their comments say now."""
        lang, now = language(path), [u.text for u in units(path, new)]
        return {text for text, _, remarks in self.tests
                if substance(text, lang, remarks) in {substance(t, lang, remarks) for t in now}}

    def remarked(self, path, new):
        """True when a listed test only got other comments."""
        return bool(self.standing(path, new) - {u.text for u in units(path, new)})

    def lost(self, path, new):
        """What a new version of the file breaks: (the rule, why)."""
        listed = Counter(text for text, _, _ in self.tests)
        before, after = (Counter(u.text for u in units(path, t)) for t in (self.text, new))
        if before - listed - after:
            return 12, "a test that is not on the list was changed or removed."
        if not self.around and new is not None and not same_frame(path, self.text, new):
            return 3, "the code around the listed tests was changed."
        gone = listed - after
        if self.remarked(path, new):
            return 12, "only the comments of a listed test were changed, and the list asks for a fix."
        if any(gone[text] and fix != "delete" for text, fix, _ in self.tests) and not after - before:
            return 12, "a listed test was removed, and the list asks for a rewrite."
        return None


def check_file(change, rule_ids=(), judge_globs=(), blocks=frozenset(), own_packages=(), opened=None):
    path, old, new = change.path, change.old, change.new
    if old == new:
        return []
    kind = change.kind(judge_globs)
    lang = language(path)
    if kind == "lock":
        return [Violation(26, path, "this file is part of the lock.")]
    if kind == "judge":
        return [Violation(14, path, "this file decides which tests run and block.")]
    if kind == "rules":
        if old is not None and (new is None or not _kept_in_order(old, new)):
            return [Violation(26, path, "approved rules were changed or removed.")]
        return []
    if kind == "case":
        if old is not None and (new is None or not _kept_in_order(old, new)):
            return [Violation(9, path, "saved failing cases were removed or changed.")]
        return []
    if kind == "snapshot":
        return [Violation(5, path, "a snapshot records current output.")]
    if _test_config(path, old or ("{}" if path.endswith("package.json") else "")) != _test_config(path, new):
        return [Violation(14, path, "the test settings in this file changed.")]

    if old is not None and new is not None and only_cites(old, new, lang, rule_ids) and not (opened and opened.remarked(path, new)):
        return []
    found = []
    if opened:
        # Judged against the base branch, however often the listed tests were rewritten since.
        old = opened.text
        if lost := opened.lost(path, new):
            return [Violation(lost[0], path, lost[1])]
        if new is None:
            return []
        old_product, old_tests = split(path, old) if kind == "source" else ("", old)
        new_product, new_tests = split(path, new) if kind == "source" else ("", new)
    elif kind == "test":
        if old is not None:
            return [Violation(_why(old, new, lang), path, "an existing test file is read-only; new tests go in new files.")]
        old_tests, new_tests, new_product = "", new, ""
    else:
        old_product, old_tests = split(path, old)
        new_product, new_tests = split(path, new)
        kept = Counter(u.text for u in units(path, new))
        lost = Counter(u.text for u in units(path, old)) - kept
        gated = Counter(test_headers(path, old)) - Counter(test_headers(path, new))
        if lost or gated or not _kept_in_order(old_tests, new_tests):
            found.append(Violation(_why(old_tests, new_tests, lang), path, "existing test code was changed."))
        added = _added(old_product, new_product, lang, strings="words")
        found += [Violation(rule, path, f"new code {what}") for rule, pattern, what in ADDED_PRODUCT
                  if re.search(pattern, added, re.M)]

    found += _new_test_text(path, _added(old_tests, new_tests, lang, strings=True))
    found += [Violation(rule, path, f"new code {what}")
              for rule, what in added_findings(path, lang, old_tests, new_tests, product=False)]
    if kind == "source":
        found += [Violation(rule, path, f"new code {what}")
                  for rule, what in added_findings(path, lang, old_product, new_product, product=True)]
    if blocks & (_windows(mask(new_tests or "", lang)) - _windows(mask(old_tests, lang))):
        found.append(Violation(17, path, "test code repeats a block of the product code."))
    found += _mocks(path, _added(old_tests, new_tests, lang, strings="words"), own_packages, path)
    existing = Counter(u.text for u in units(path, old))
    seen = Counter()
    for unit in units(path, new):
        seen[unit.text] += 1
        if seen[unit.text] > existing[unit.text]:
            found += _new_unit(path, unit, rule_ids)
    if kind == "test" and lang == "other" and re.search(ASSERTS, mask(new or "", lang)):
        found.append(Violation(21, path, "no property-test detector exists for this language."))
    return found


def _touches_tests(change, judge_globs):
    kind = change.kind(judge_globs)
    if kind == "test":
        return change.old != change.new
    return kind == "source" and split(change.path, change.old)[1] != split(change.path, change.new)[1]


def _touches_product(change, judge_globs):
    if change.kind(judge_globs) != "source" or language(change.path) == "other":
        return False
    return split(change.path, change.old)[0].strip() != split(change.path, change.new)[0].strip()


def touches_code(change, judge_globs):
    """True when product code changed, in any language."""
    if language(change.path) != "other":
        return _touches_product(change, judge_globs)
    return change.kind(judge_globs) == "source" and (
        is_code(change.path, change.old) or is_code(change.path, change.new))


def _shape(path):
    """What a test runner goes by: the folder and the parts of the name that mark a test."""
    folder, _, name = path.rpartition("/")
    return folder, name.startswith("test_"), re.search(r"((?:[._](?:test|spec)|Tests?)?\.[^.]+)?$", name).group(0)


def _moved(changes, judge_globs):
    """Paths of tests renamed with the same content to a name the runner still collects."""
    tests = [c for c in changes if c.kind(judge_globs) == "test"]
    gone = [c for c in tests if c.new is None]
    moved = set()
    for new in (c for c in tests if c.old is None):
        for old in gone:
            if old.path not in moved and old.old == new.new and _shape(old.path) == _shape(new.path):
                moved |= {old.path, new.path}
                break
    return moved


def check(changes, rule_ids=(), judge_globs=(), blocks=frozenset(), own_packages=(), approved=(), tests_only=False,
          opened=None):
    """All violations in a change set. `rule_ids` and `opened`, {path: Opened}, come from the base branch only."""
    renamed = _moved(changes, judge_globs)
    found = []
    for c in changes:
        if c.path in approved or c.path in renamed:
            continue
        found += check_file(c, rule_ids, judge_globs, blocks, own_packages, (opened or {}).get(c.path))

    tests = [c for c in changes if _touches_tests(c, judge_globs)]
    product = [c.path for c in changes if _touches_product(c, judge_globs)]
    rewrote = [c.path for c in tests if c.old is not None and c.kind(judge_globs) == "test" and c.path not in approved]
    if product and tests_only:
        found.append(Violation(22, ", ".join(product), "product code changed in a test-only job."))
    if product and rewrote:
        found.append(Violation(22, ", ".join(product), "product code and existing tests changed together."))
    if tests and any(c.kind(judge_globs) == "rules" for c in changes):
        found.append(Violation(16, ".test-lock/rules", "rules and their tests are in one change."))
    return found
