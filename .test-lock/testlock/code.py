"""Finding test functions in source text."""
import re
from dataclasses import dataclass

from .paths import CHECK_SCRIPT, category

LANGS = {
    "rs": "rust", "py": "python", "js": "js", "jsx": "js", "ts": "js", "tsx": "js", "mjs": "js", "cjs": "js",
    "go": "go",
}


def language(path):
    return LANGS.get(path.rsplit(".", 1)[-1], "other")


# Files that hold data, settings or prose rather than code.
DATA = frozenset("""adoc avif cfg conf css csv editorconfig gif gitattributes gitignore gitkeep gitmodules html ico ini
jpeg jpg json json5 jsonc jsonl less lock map md mdx mod mp3 mp4 otf pdf png properties rst sass scss snap sum svg toml
tsv ttf txt webp woff woff2 work xml yaml yml""".split())


def is_code(path, text):
    """True for a file that runs, in any language. One without a suffix has to say what runs it."""
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() not in DATA if "." in name else (text or "").startswith("#!")


_STRINGS = {
    "rust": r'r(#*)".*?"\1|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\\n])\'',
    "python": r'""".*?"""|\'\'\'.*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'',
    "js": r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`',
    "go": r'"(?:\\.|[^"\\\n])*"|`[^`]*`|\'(?:\\.|[^\'\\\n])*\'',
}
_COMMENTS = {"rust": r"//[^\n]*|/\*.*?\*/", "python": r"#[^\n]*", "js": r"//[^\n]*|/\*.*?\*/", "go": r"//[^\n]*|/\*.*?\*/"}


def _blank(text):
    return re.sub(r"[^\n]", " ", text)


# A string holding one name or path, such as a module to mock or an environment variable.
_WORD = re.compile(r"(['\"`])[\w.@~/-]*\1")


def _pattern(lang):
    """Matches each string, as `s`, and each comment, as `c`."""
    return re.compile(f"(?P<s>{_STRINGS[lang].replace(chr(92) + '1', '(?P=h)').replace('r(#*)', 'r(?P<h>#*)')})"
                      f"|(?P<c>{_COMMENTS[lang]})", re.S)


def trimmed(text, lang):
    """The text without the blanks at the end of its lines, which count only inside a string."""
    if lang not in _STRINGS:
        return text
    strings = [m.span() for m in _pattern(lang).finditer(text) if m["s"] is not None]
    return re.sub(r"[ \t]+$", lambda m: m[0] if any(a < m.start() < b for a, b in strings) else "", text, flags=re.M)


def mask(text, lang, strings=True):
    """Blank out comments (and strings), keeping every offset and line.

    strings="words" keeps one-word strings and blanks the rest, so code quoted inside a string is not read as code.
    """
    if lang not in _STRINGS:
        return text

    def swap(match):
        if match.group("c") is not None:
            return _blank(match.group("c"))
        quoted = match.group("s")
        if strings == "words":
            return quoted if _WORD.fullmatch(quoted) else _blank(quoted)
        return _blank(quoted) if strings else quoted

    return _pattern(lang).sub(swap, text)


def closing(masked, start, pair="{}"):
    """Offset just past the bracket that closes the first opening bracket at or after start."""
    depth = 0
    for i in range(start, len(masked)):
        if masked[i] == pair[0]:
            depth += 1
        elif masked[i] == pair[1]:
            depth -= 1
            if depth == 0:
                return i + 1
    return len(masked)


@dataclass(frozen=True)
class Unit:
    name: str
    start: int
    end: int
    text: str
    generated: bool


def _leading(text, start):
    """Move start back over the attributes, decorators and comments that belong to a test."""
    at = text.rfind("\n", 0, start) + 1
    while at > 0:
        previous = text.rfind("\n", 0, at - 1) + 1
        if not text[previous:at].lstrip().startswith(("#", "//", "@", "/*", "*")):
            break
        at = previous
    return at


def _unit(text, name, head, end, generated):
    start = _leading(text, head)
    return Unit(name, start, end, text[start:end].strip(), generated)


def _rust(text):
    masked = mask(text, "rust")
    proptests = [(m.start(), closing(masked, m.end())) for m in re.finditer(r"\bproptest!\s*", masked)]
    found = []
    attr = r"#\[(?:test|quickcheck|tokio::test|test_case)\b[^\]]*\]"
    for m in re.finditer(attr + r"(?:\s*#\[[^\]]*\])*\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)", masked):
        end = closing(masked, m.end())
        generated = "quickcheck" in m.group(0) or any(a <= m.start() < b for a, b in proptests)
        found.append(_unit(text, m.group(1), m.start(), end, generated))
    return found


def _decorated(lines, raw, number):
    """The first line of the decorators and comments above a def, including ones that run over several lines."""
    start, depth = number, 0
    for above in range(number - 1, -1, -1):
        depth += sum(lines[above].count(c) for c in ")]}") - sum(lines[above].count(c) for c in "([{")
        if depth > 0:
            continue
        if depth < 0 or not raw[above].lstrip().startswith(("@", "#")):
            break
        start = above
    return start


def _python(text):
    masked = mask(text, "python")
    lines = masked.split("\n")
    raw = text.split("\n")
    found = []
    offset = 0
    for number, line in enumerate(lines):
        m = re.match(r"(\s*)(?:async\s+)?def\s+(test\w*)", line)
        if m:
            indent = len(m.group(1))
            last = number
            depth = 0
            for later in range(number, len(lines)):
                body = lines[later]
                inside = depth > 0
                depth += sum(body.count(c) for c in "([{") - sum(body.count(c) for c in ")]}")
                if later > number and not inside and body.strip() and len(body) - len(body.lstrip()) <= indent:
                    break
                # A comment that is not inside the function belongs to what comes next.
                above = not body.strip() and raw[later].lstrip().startswith("#") and len(raw[later]) - len(raw[later].lstrip()) <= indent
                if raw[later].strip() and not above:
                    last = later
            end = sum(len(x) + 1 for x in lines[: last + 1]) - 1
            unit = _unit(text, m.group(2), sum(len(x) + 1 for x in lines[: _decorated(lines, raw, number)]), end, False)
            found.append(Unit(unit.name, unit.start, unit.end, unit.text,
                              bool(re.search(r"^\s*@(?:\w+\.)?given\b", mask(unit.text, "python"), re.M))))
        offset += len(line) + 1
    return found


_ALIAS = re.compile(r"\b(?:const|let|var)\s+([\w$]+)\s*=\s*(?:it|test)(?:\s*\.\s*\w+)*\s*(?=[;\n]|$)")


def _js(text):
    masked = mask(text, "js")
    found = []
    # A test can go by another name, as in `const run = it`.
    names = "|".join(["it", "test", *map(re.escape, _ALIAS.findall(masked))])
    for m in re.finditer(rf"(?<![.\w$])(?:{names})((?:\s*\.\s*\w+)*)\s*(?=\()", masked):
        opening, end = m.end(), closing(masked, m.end(), "()")
        # it.each(table)(title, ...): the title and the test are in the last pair of brackets.
        while after := re.compile(r"\s*\(").match(masked, end):
            opening, end = after.end() - 1, closing(masked, after.end() - 1, "()")
        body = masked[m.start():end]
        title = re.match(r"\(\s*(['\"`])(.*?)\1", text[opening:end], re.S)
        generated = re.search(r"\bprop\b", m.group(1)) is not None or bool(re.search(r"\bfc\.(assert|check)\b", body))
        found.append(_unit(text, title.group(2) if title else "test", m.start(), end, generated))
    return found


def _go(text):
    masked = mask(text, "go")
    found = []
    for m in re.finditer(r"^func\s+((?:Test|Fuzz)\w*)\s*\(", masked, re.M):
        end = closing(masked, m.end())
        generated = m.group(1).startswith("Fuzz") or bool(re.search(r"\b(quick|rapid)\.Check", masked[m.start():end]))
        found.append(_unit(text, m.group(1), m.start(), end, generated))
    return found


# An assertion that is made, not one that is only imported.
_MAKES_CHECKS = re.compile(r"\b(?:assert[\w.]*!?|expect)\s*\(|^\s*assert(?!(?:s|ed|ing|ions?)\b)\w*[ \t]+[^\s=]", re.M)
_REMARK = re.compile(r"^\s*(?:#|//).*$", re.M)
# In a shell script: text that is only printed, and comments. Other quoted text can be code, as in node -e "assert(x)".
_PRINTED = re.compile(
    r"""\b(?:echo|printf)(?:[ \t]+(?:-\w+|'[^'\n]*'|"(?:\\.|[^"\\`$\n]|\$(?!\())*"))+(?=[ \t]*(?:>&2[ \t]*)?(?:;|&&|\|\||$))|"""
    r"""(?P<kept>'[^'\n]*'|"(?:\\.|[^"\\\n])*"|\\.)|(?<!\S)#[^\n]*""", re.M)


def kind_of(path, text, judge_globs=()):
    """The category of a file with this text. A scripts/test-* file is a test when it makes checks."""
    kind = category(path, judge_globs)
    if kind != "source" or not CHECK_SCRIPT.match(path) or not text or not is_code(path, text):
        return kind
    lang = language(path)
    code = _PRINTED.sub(lambda m: m["kept"] or "", _REMARK.sub("", text)) if lang == "other" else mask(text, lang)
    return "test" if _MAKES_CHECKS.search(code) else kind


def units(path, text):
    lang = language(path)
    # Only Rust keeps tests beside product code; elsewhere a test runner reads test files.
    if lang != "rust" and kind_of(path, text) != "test":
        return []
    finder = {"rust": _rust, "python": _python, "js": _js, "go": _go}.get(lang)
    return finder(text) if finder and text else []


def _test_modules(path, text):
    """(start, brace, masked text) of each Rust cfg(test) module, starting at its first attribute."""
    if language(path) != "rust" or not text:
        return
    masked = mask(text, "rust")
    for m in re.finditer(r"#\[cfg\(test\)\]", masked):
        brace, semi = masked.find("{", m.end()), masked.find(";", m.end())
        if brace != -1 and (semi == -1 or brace < semi):
            start = m.start()
            while above := re.search(r"#\[[^\[\]]*\]\s*\Z", masked[:start]):
                start = above.start()
            yield start, brace, masked


def test_headers(path, text):
    """Each Rust test module's attributes, outside and inside it. Any one of them can switch its tests off."""
    for start, brace, masked in _test_modules(path, text):
        end = re.compile(r"(?:\s*#!\[[^\[\]]*\])*").match(masked, brace + 1).end()
        yield " ".join(text[start:end].split())


def test_regions(path, text):
    """Spans of a source file that are test code: Rust cfg(test) modules and test functions."""
    spans = [(start, closing(masked, brace)) for start, brace, masked in _test_modules(path, text)]
    spans += [(u.start, u.end) for u in units(path, text)]
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def split(path, text):
    """(product code, test code) of a source file."""
    text = text or ""
    product, tests, at = [], [], 0
    for start, end in test_regions(path, text):
        product.append(text[at:start])
        tests.append(text[start:end])
        at = end
    product.append(text[at:])
    return "".join(product), "\n".join(tests)
