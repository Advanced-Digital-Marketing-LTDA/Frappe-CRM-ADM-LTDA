"""The repository the lock is protecting."""
import hashlib
import json
import os
import re
import subprocess
from fnmatch import fnmatch
from functools import cached_property

from .catalog import Violation
from .change import IN_COMMENTS, Change, Opened, check, frame, product_blocks, same_frame
from .command import segments
from .code import kind_of, language, units
from .paths import category

CONFIG = ".test-lock/config.json"
# The bad tests that the owner opened for fixing, and the deny rules that hold every other test.
LIST, SETTINGS_FILE = ".test-lock/audit.json", ".claude/settings.json"
# How the list names the code around the tests of a file.
AROUND = "(around the tests)"
RULE_ID = re.compile(r"^\s*[-*]\s*(R-[\w.-]+)\s*:", re.M)
INSTALLED = ("lock", "judge", "rules")


def checked_root(root):
    """An absolute directory, so it can never be read as a git option."""
    real = os.path.realpath(root)
    if not os.path.isdir(real):
        raise ValueError(f"not a directory: {root}")
    return real


def checked_ref(ref):
    """A commit or branch name, never an option."""
    if ref is not None and not re.fullmatch(r"[\w./@{}^~][\w./@{}^~+-]*", ref):
        raise ValueError(f"not a ref: {ref}")
    return ref


def git(root, *args):
    return subprocess.run(["git", "-C", checked_root(root), *args], capture_output=True, check=True).stdout.decode(errors="replace")


def root_of(path):
    """The git root holding path, or None."""
    while path and not os.path.isdir(path):
        path = os.path.dirname(path)
    run = subprocess.run(["git", "-C", path or ".", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return run.stdout.strip() if run.returncode == 0 else None


def locked_near(cwd):
    """Locked repositories at cwd or directly below it."""
    found = {root_of(cwd)}
    if os.path.isdir(cwd):
        found |= {os.path.join(cwd, n) for n in os.listdir(cwd) if os.path.isdir(os.path.join(cwd, n, ".git"))}
    return sorted(r for r in found if r and is_locked(r))


def is_locked(root):
    if os.path.isfile(os.path.join(root, CONFIG)):
        return True
    heads = subprocess.run(["git", "-C", root, "cat-file", "-e", f"HEAD:{CONFIG}"], capture_output=True)
    return heads.returncode == 0


COMMANDS = ("setup_command", "test_command", "mutation_command", "cases_command")
# Files a script reads, which a flag may name before the script itself.
SETTINGS = (".cfg", ".conf", ".ini", ".json", ".toml", ".txt", ".yaml", ".yml")
# Options whose value the program runs or reads ahead of the script, so it decides what passes too.
LOADERS = ("-r", "--require", "--import", "--loader", "--experimental-loader", "--preload", "--rcfile",
           "--init-file", "--config", "BASH_ENV")
# Options that take no value, with every --no one. After any other, the next word may be its value or the script.
SWITCHES = ("--", "--posix", "--login", "--verbose", "--quiet", "--strict", "--expose-gc", "--enable-source-maps",
            "--trace-warnings", "--allow-all")
# Short options that run no value of their own, trusted only after the program that reads them so.
SHORT_SWITCHES = {**dict.fromkeys(("sh", "bash", "dash", "zsh"), ("-e", "-u", "-x")),
                  **dict.fromkeys(("python", "python3"), ("-m", "-u"))}


def _named(command, folder=""):
    """For each simple command, one (word, path patterns) for each word, seen from the folder it runs in.
    A `sh -c` string is its own commands, and stands in its outer command as a script already found."""
    outer = []
    for words, _, separator in segments(command):
        if words[:1] == ["cd"] and len(words) > 1:
            folder = os.path.join(folder, words[1])
        else:
            named = []
            for word in words:
                if " " in word:
                    yield from _named(word, folder)
                    named.append((word, None))
                    continue
                module = word.replace(".", "/")
                forms = (word, word.split("=", 1)[-1], f"{module}.py", f"{module}/__main__.py")
                named.append((word, [os.path.normpath(os.path.join(folder, form)) for form in forms]))
            yield named
        if separator == "(":
            outer.append(folder)
        elif separator == ")" and outer:
            folder = outer.pop()


def command_files(config, tracked):
    """The scripts the commands call, named as a path, a glob or a Python module.

    In each simple command the first tracked file that cannot be a flag's value is the script. What follows it
    is its input, which the change is free to edit. Ahead of the script, the values of LOADERS, settings files
    and any word that may be a flag's value or the script are locked too. A value joined to its flag, as in
    `--input=src/a.py`, is locked only when no script follows."""
    found = set()
    for name in COMMANDS:
        for named in _named(config.get(name, "")):
            found |= _scripts(named, tracked)
    return tuple(sorted(found))


def _scripts(named, tracked):
    found, held, loading, valued, short = set(), set(), False, False, ()
    for word, patterns in named:
        short = short or SHORT_SWITCHES.get(os.path.basename(word), ())
        if patterns is None:
            return found
        matched = {f for f in tracked if any(f == p or fnmatch(f, p) for p in patterns)}
        option, joined, _ = word.partition("=")
        loads = loading or bool(joined) and option in LOADERS
        loading = word in LOADERS
        unsure = valued
        valued = word.startswith("-") and not (joined or word.startswith("--no") or word in SWITCHES + short)
        if loads or unsure:
            found |= matched
        elif joined or word.startswith("-"):
            found |= {f for f in matched if f.endswith(SETTINGS)}
            held |= matched
        else:
            found |= matched
            if any(not f.endswith(SETTINGS) for f in matched):
                return found
    return found | held


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def opened_in(listed, text_of):
    """{path: Opened} for the listed tests that still stand as they were listed. A test that was fixed is locked again."""
    found = {}
    for path in sorted({entry["path"] for entry in listed}):
        text = text_of(path)
        if text is None:
            continue
        fixes = {e["digest"]: (e["fix"], bool(IN_COMMENTS & set(e["rules"]))) for e in listed if e["path"] == path}
        tests = tuple((u.text, *fixes[digest(u.text)]) for u in units(path, text) if digest(u.text) in fixes)
        around = digest(frame(path, text)) in fixes
        if tests or around:
            found[path] = Opened(text, tests, around)
    return found


def lock_paths(settings, paths):
    """The settings with a deny rule and a sandbox rule for each path."""
    data = json.loads(json.dumps(settings))
    permissions = data.setdefault("permissions", {})
    permissions["deny"] = sorted(set(permissions.get("deny", [])) | {f"Edit(/{p})" for p in paths})
    files = data.setdefault("sandbox", {}).setdefault("filesystem", {})
    files["denyWrite"] = sorted(set(files.get("denyWrite", [])) | {f"./{p}" for p in paths})
    return json.dumps(data, indent=2) + "\n"


def show(root, ref, path):
    """The file at a commit, or None if it is not there."""
    run = subprocess.run(["git", "-C", checked_root(root), "show", "--end-of-options", f"{checked_ref(ref)}:{path}"], capture_output=True)
    return run.stdout.decode(errors="replace") if run.returncode == 0 else None


def read(root, path):
    """The file as git would store it: a symlink is its target's name."""
    base = checked_root(root)
    full = os.path.normpath(os.path.join(base, path))
    if not full.startswith(base + os.sep):
        raise ValueError(f"outside the repository: {path}")
    if os.path.islink(full):
        return os.readlink(full)
    if not os.path.isfile(full):
        return None
    with open(full, encoding="utf-8", errors="replace", newline="") as handle:
        return handle.read()


class Repo:
    """A locked repository, seen as the change from its base to the working tree or to a commit."""

    def __init__(self, root, base=None, head=None):
        base, head = checked_ref(base), checked_ref(head)
        self.root, self.head = root, head
        config_text = show(root, base, CONFIG) if base else read(root, CONFIG) or show(root, "HEAD", CONFIG)
        self.installing = config_text is None
        self.config = json.loads(config_text or show(root, head, CONFIG))
        self.base = base or git(root, "merge-base", "HEAD", f"origin/{self.config['base_branch']}").strip()
        if not base:
            self.installing = show(root, self.base, CONFIG) is None

    @cached_property
    def judge_globs(self):
        """The config's globs, and every file of the base branch that its commands name."""
        return tuple(self.config.get("judge_globs", ())) + command_files(self.config, self.tracked(self.base))

    def category(self, path, *texts):
        """The file's kind, going by the first of these texts that is there."""
        return kind_of(path, next((t for t in texts if t is not None), None), self.judge_globs)

    def tracked(self, ref):
        return set(filter(None, git(self.root, "ls-tree", "-r", "-z", "--name-only", ref).split("\0")))

    def changed_paths(self, since):
        args = ["diff", "--name-only", "-z", "--no-renames", since] + ([self.head] if self.head else [])
        paths = set(filter(None, git(self.root, *args).split("\0")))
        if not self.head:
            paths |= set(filter(None, git(self.root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")))
        return paths

    def now(self, path):
        return show(self.root, self.head, path) if self.head else read(self.root, path)

    def reaches(self, old, new):
        """True when one commit is in the history of the other."""
        return subprocess.run(["git", "-C", self.root, "merge-base", "--is-ancestor", old, new],
                              capture_output=True).returncode == 0

    def follows_base(self):
        """True when the checked-out branch tracks the base branch itself."""
        return git(self.root, "rev-parse", "--symbolic-full-name", "@{upstream}").strip() == (
            f"refs/remotes/origin/{self.config['base_branch']}")

    def left_behind(self, path, text, now):
        """True when a test is absent or different only because the work moved to another branch, or the base moved on.

        The file is as the base branch has it, and nothing since the base touched it. The test still stands word for
        word on a pushed branch that is not part of this work, or the base branch had it before and replaced it."""
        since = git(self.root, "log", "--format=%H", f"{self.base}..HEAD", "--", f":(literal){path}")
        if since or now != show(self.root, "HEAD", path):
            return False
        blob = subprocess.run(["git", "-C", self.root, "hash-object", "--stdin"], input=text.encode(),
                              capture_output=True, check=True).stdout.decode().strip()
        pushed = git(self.root, "for-each-ref", "--no-merged", "HEAD", "--format=%(objectname)", "refs/remotes").split()
        replaced = git(self.root, "log", "--format=%H", self.base, "--", f":(literal){path}").split()
        held = subprocess.run(["git", "-C", self.root, "cat-file", "--batch-check=%(objectname)"], capture_output=True,
                              input="".join(f"{commit}:{path}\n" for commit in pushed + replaced).encode(), check=True)
        return blob in held.stdout.decode(errors="replace").split("\n")

    def changes(self, overrides=None, pinned=None):
        """Changes since the base, plus edits to tests that were already pushed or have already failed."""
        overrides = overrides or {}
        current = lambda p: overrides[p] if p in overrides else self.now(p)
        paths = self.changed_paths(self.base) | set(overrides)
        found = [Change(p, show(self.root, self.base, p), current(p)) for p in sorted(paths)]
        frozen = {p: old for p, old in (pinned or {}).items() if current(p) == old or not self.left_behind(p, old, current(p))}
        upstream = subprocess.run(["git", "-C", self.root, "rev-parse", "--verify", "-q", "@{upstream}"],
                                  capture_output=True)
        # What the base branch gained since is no loss here: its tests are compared at the commit this work starts from.
        if upstream.returncode == 0 and not self.head and not self.follows_base():
            behind = self.reaches("HEAD", "@{upstream}")
            for p in self.changed_paths("@{upstream}") | set(overrides):
                old = show(self.root, "@{upstream}", p)
                if old is None or self.category(p, old) not in ("test", "case"):
                    continue
                # A clone that is only behind has not lost what it has yet to fetch.
                if behind and current(p) == show(self.root, "HEAD", p):
                    continue
                # A file that matches the base again came from there, unless the base never had it.
                base = show(self.root, self.base, p)
                if base is None or current(p) != base:
                    frozen.setdefault(p, old)
        found += [Change(p, old, current(p)) for p, old in sorted(frozen.items()) if current(p) != old]
        return found

    def rule_ids(self):
        ids = set()
        for path in self.tracked(self.base):
            if category(path) == "rules":
                ids |= set(RULE_ID.findall(show(self.root, self.base, path)))
        return ids

    def own_packages(self):
        names = set()
        for path in self.tracked(self.base):
            parts = path.split("/")
            if parts[0] in ("src", "lib") and len(parts) > 1:
                parts = parts[1:]
            if path.endswith(".py"):
                names.add(parts[0].removesuffix(".py"))
        return names

    def blocks(self, changes):
        """Blocks of product code in the languages of the new tests."""
        wanted = {language(c.path) for c in changes if c.new is not None} - {"other"}
        if not wanted:
            return set()
        paths = [p for p in self.tracked(self.base) | {c.path for c in changes}
                 if language(p) in wanted and self.category(p) == "source"]
        sources = {p: self.now(p) for p in paths}
        return product_blocks({p: t for p, t in sources.items() if t and self.category(p, t) == "source"})

    @cached_property
    def opened(self):
        """The test files the owner opened, by the list on the base branch."""
        listed = json.loads(show(self.root, self.base, LIST) or '{"tests": []}')["tests"]
        return opened_in(listed, lambda path: show(self.root, self.base, path))

    def fixed(self):
        """The opened files whose last listed test this change fixes, except those it deletes."""
        done = []
        for path, was in self.opened.items():
            now = self.now(path)
            if now is None:
                continue
            if not was.standing(path, now) and not (was.around and same_frame(path, was.text, now)):
                done.append(path)
        return done

    def relocked(self):
        """The settings file as this change has to leave it."""
        return lock_paths(json.loads(show(self.root, self.base, SETTINGS_FILE) or "{}"), self.fixed())

    def violations(self, overrides=None, pinned=None, approved=(), tests_only=False):
        changes = self.changes(overrides, pinned)
        if self.installing:
            changes = [c for c in changes if self.category(c.path) not in INSTALLED]
        found = []
        if self.opened and self.fixed():
            again = self.relocked()
            changes = [c for c in changes if c.path != SETTINGS_FILE or c.new != again]
            # Work in progress may still change the file, so only a finished change has to lock it again.
            if self.head and self.now(SETTINGS_FILE) != again:
                found.append(Violation(26, SETTINGS_FILE, "the last listed test of a file is fixed, so run `audit --relock`."))
        return found + check(changes, rule_ids=self.rule_ids(), judge_globs=self.judge_globs, blocks=self.blocks(changes),
                             own_packages=self.own_packages(), approved=approved, tests_only=tests_only, opened=self.opened)

    def fingerprint(self):
        digest = hashlib.sha256()
        for c in self.changes():
            digest.update(f"{c.path}\0{c.new}\0".encode())
        return digest.hexdigest()
