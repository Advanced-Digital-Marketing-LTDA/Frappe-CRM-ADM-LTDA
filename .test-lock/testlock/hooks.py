"""Claude Code hook events."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shlex
import tempfile
from collections import Counter
from fnmatch import fnmatch
from pathlib import Path

from . import audit
from .borrowed import UNBACKED_CLAIM
from .catalog import Violation, report
from .command import OPENERS, SHELLS, check_command, opening, reads_only, segments, starts_tests, writes
from .guard import install_pre_push, installed
from .repo import Repo, is_locked, locked_near, read, root_of, show

PROTECTED = {"test": 12, "case": 9, "snapshot": 5, "judge": 14, "lock": 26, "rules": 26}
MCP_WRITE = re.compile(r"merge_pull_request|enable_pr_auto_merge|push_files|create_or_update_file|delete_file")
FAILED = re.compile(r"test result: FAILED|\b[1-9]\d* failed\b|--- FAIL|^FAIL\b|panicked at|AssertionError", re.M)
CLAIM = re.compile(r"\btests?\b[^.\n]{0,60}\b(pass(ed|es|ing)?|green)\b|\bCI\b[^.\n]{0,20}\bgreen\b|" + UNBACKED_CLAIM, re.I)
# A script handed to an interpreter that writes or removes files.
INLINE_WRITE = re.compile(r"\b(python3?|node|ruby|perl)\b[^\n]*(\s-[ce]\b|<<)")
FILE_CHANGE = re.compile(r"open\([^)]*['\"][wax]b?\+?['\"]|write_text|write_bytes|writeFile|appendFile|unlink|rmtree|"
                         r"\.remove\(|\.rename\(|\.replace\(|rmSync|renameSync")
# Commands that only read, or put files back from the index or HEAD. They stay open while a change is refused.
_PATHS = r"(\s+(?!-)[\w./*-]+)+"
RESTORE = re.compile(
    r"\s*(cd\s+[\w./~-]+\s*&&\s*)?git\s+(restore(\s+--(staged|worktree))*(\s+--)?" + _PATHS
    + r"|checkout(\s+HEAD)?\s+--" + _PATHS
    + r"|(status|diff|log|show)(\s+(?!--ou|-o)[^\s;&|<>`$]+)*)\s*")
# Names that switch the hooks off or grant approvals.
SELF_GRANT = re.compile(r"disableAllHooks|(approvals|kept)\.json|\.claude/(test-lock|plugins)")
# In a repository that is not locked yet, only what the owner keeps and what the audit stored matter.
SELF_KEEP = re.compile(r"\bkept\.json|\.claude/test-lock\b")


def home():
    return Path(os.path.expanduser("~")) / ".claude"


def state_dir():
    path = home() / "test-lock"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load(name):
    path = state_dir() / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def save(name, data):
    """Swap the whole file in, so nobody reads half of one."""
    with tempfile.NamedTemporaryFile("w", dir=state_dir(), delete=False) as handle:
        json.dump(data, handle)
    os.replace(handle.name, state_dir() / f"{name}.json")


@contextlib.contextmanager
def held(name):
    """Hook calls run at once. One at a time may read, change and save a state file."""
    with open(state_dir() / f"{name}.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def session(event):
    return "session-" + re.sub(r"\W", "", event.get("session_id", ""))


def approved_for(root):
    return set(load("approvals").get(root, []))


def current(repo, state, **extra):
    pinned = state.get("pinned", {}).get(repo.root, {})
    return repo.violations(pinned=pinned, approved=approved_for(repo.root),
                           tests_only=state.get("tests_only", False), **extra)


def introduced(repo, state, path, text):
    """Violations that writing `text` to `path` would add."""
    before = Counter(current(repo, state))
    after = Counter(current(repo, state, overrides={path: text}))
    return list((after - before).elements())


def proposed(tool, data, old):
    if tool == "Write":
        return data["content"]
    if tool == "NotebookEdit":
        return data.get("new_source", "")
    if old is None:
        return data["new_string"]
    return old.replace(data["old_string"], data["new_string"], -1 if data.get("replace_all") else 1)


def off_limits(path):
    """Claude's own settings, plugins and lock state."""
    claude = str(home())
    return any(path == os.path.join(claude, n) or path.startswith(os.path.join(claude, n) + os.sep)
               for n in ("plugins", "test-lock", "settings.json", "settings.local.json"))


def shell_script(words):
    """The words before the shell a command starts, as in `env bash -c 'cd repo'`, and the script it is given, or None."""
    shell = next((i for i, w in enumerate(words) if os.path.basename(w) in SHELLS), len(words))
    for flag, script in zip(words[shell + 1:], words[shell + 2:]):
        if re.fullmatch(r"-\w*c", flag):
            return words[:shell], script
    return words, None


def run_in(words, here):
    """The folders a program runs in when its options name one, or the ones it is started from."""
    given = []
    for word, after in zip(words, [*words[1:], ""]):
        if word in ("-C", "--chdir", "--directory"):
            given.append(after)
        elif glued := re.fullmatch(r"(?:-C|--chdir=|--directory=)(.+)", word):
            given.append(glued[1])
    if not given:
        return here
    # git and make add several up. For env the last one wins.
    ways = [given, *([folder] for folder in given)]
    return {os.path.realpath(os.path.join(place, *map(os.path.expanduser, way))) for place in here for way in ways}


def started(words, here, found):
    """The folders a program, or the script it hands to a shell, works in."""
    before, script = shell_script(words)
    starts = run_in(before, here)
    if script is None:
        return starts
    return starts | {folder for place in starts for folder in places(script, place, frozenset(found))}


def existing(path):
    """The folder, or the nearest one above it that is there."""
    while not os.path.isdir(path):
        path = os.path.dirname(path)
    return path


def landings(words, path):
    """The folders this `cd` to a path may enter, and whether it is sure to enter the only one."""
    plain, real = os.path.normpath(path), os.path.realpath(path)
    if any(w.startswith("-") and "P" in w for w in words):
        plain = real
    # After a link, `..` can mean the folder that holds the link or the one above where it leads.
    folders = {plain} if os.path.realpath(plain) == real else {plain, real}
    return folders, len(folders) == 1 and os.path.isdir(path) and os.path.isdir(plain)


def places(command, cwd, known=frozenset()):
    """The folders the command starts in and may move to, with the ones already known.

    Plain commands joined by `&&`, `;` or new lines are followed move by move. Where a move may not run, may fail, may
    not last or goes back, every folder found so far can be the one the next move starts from."""
    parsed = segments(command)
    plain = all(after in ("&&", ";", "") and not set(words[:opening(words)]) & OPENERS for words, _, after in parsed)
    found, inner, here, certain = {cwd} | known, set(), {cwd}, plain
    for words, _, after in parsed:
        words = words[opening(words):]
        to = [w for w in words[1:] if not w.startswith("-")]
        if words[:1] in (["cd"], ["pushd"]) and to:
            # A folder the command may make itself can be a start, but none below one that is not there.
            moves = [landings(words, os.path.join(place, os.path.expanduser(to[0]))) for place in here
                     if os.path.isdir(os.path.dirname(place))]
            moved = {folder for folders, _ in moves for folder in folders}
            found |= moved
            # What follows `&&` runs only when this move worked.
            certain = certain and all(sure for _, sure in moves)
            here = moved if certain else set(found)
        elif words[:1] in (["cd"], ["pushd"], ["popd"]):
            found |= {os.path.expanduser("~")} if words == ["cd"] else set()
            here, certain = set(found), False
        elif words[:1] == ["eval"]:
            for place in here:
                found = found | places(" ".join(words[1:]), place, frozenset(found))
            here, certain = set(found), False
        elif words:
            certain = False
            inner |= started(words, here, found)
        if after == ";":
            certain = plain
    return {existing(folder) for folder in found | inner}


def worked_in(command, cwd):
    """Locked repositories the command starts in, moves to, or writes into."""
    roots = {root_of(p) for p in places(command, cwd) | set(writes(command, cwd))}
    return {r for r in roots if r and is_locked(r)}


def repos_for(command, cwd):
    """The repositories the command works in, and the locked ones directly below its folders."""
    roots = worked_in(command, cwd)
    for place in places(command, cwd):
        roots |= set(locked_near(place))
    return [Repo(r) for r in sorted(roots)]


def marks(repo, found, state):
    """Each violation with the text of the files it names, so a second change to a file counts as new."""
    texts = [[c.path, c.new] for c in repo.changes(pinned=state.get("pinned", {}).get(repo.root))]

    def content(where):
        paths = where.split(" :: ")[0]
        named = {paths, *paths.split(", ")}
        # A problem can name a folder, which stands for every file in it.
        return json.dumps([t for t in texts if t[0] in named or any(t[0].startswith(f"{p}/") for p in named)])

    return [[v.rule, v.where, hashlib.sha256(content(v.where).encode()).hexdigest()] for v in found]


def meet(repos, state):
    """Remember how each repository looked before the session's first command near it."""
    seen = state.setdefault("first_seen", {})
    for repo in repos:
        # One it can't judge is not remembered: reading and putting back stay open, and all other work there is refused.
        with contextlib.suppress(ValueError):
            if repo.root not in seen:
                seen[repo.root] = {"files": repo.fingerprint(), "found": marks(repo, current(repo, state), state)}


def untouched(repo, state):
    """True when the repository is as the session first saw it, with every test that failed since still as it failed."""
    kept = all(repo.now(path) == text for path, text in state.get("pinned", {}).get(repo.root, {}).items())
    return kept and state.get("first_seen", {}).get(repo.root, {}).get("files") == repo.fingerprint()


def added(repo, state):
    """Violations in a repository beside the work that were not there when the session first saw it."""
    if untouched(repo, state):
        return []
    found = current(repo, state)
    old = state.get("first_seen", {}).get(repo.root, {}).get("found", [])
    return [v for v, mark in zip(found, marks(repo, found, state)) if mark not in old]


def names_path(pattern, path):
    """True when a command's target covers the tracked path: the file, a folder above it, or a glob."""
    return pattern in (".", path) or path.startswith(pattern + "/") or (
        any(c in pattern for c in "*?[") and fnmatch(path, pattern))


def protected_targets(repo, targets, state):
    pinned = state.get("pinned", {}).get(repo.root, {})
    tracked = repo.tracked(repo.base) | set(pinned)
    approved = approved_for(repo.root)
    found = []
    for target in targets:
        relative = os.path.relpath(target, repo.root)
        if relative.startswith(".."):
            continue
        hit = {p for p in tracked if names_path(relative, p)}
        # A new file of these kinds changes what runs or what passes.
        if repo.category(relative) in ("lock", "judge", "snapshot"):
            hit.add(relative)
        for path in sorted(hit):
            kind = repo.category(path, show(repo.root, repo.base, path), pinned.get(path))
            if kind in PROTECTED and path not in approved and path not in repo.opened and not (repo.installing and kind in ("lock", "judge", "rules")):
                found.append(Violation(PROTECTED[kind], path, "this command would create, change or delete it."))
    return found


def script_targets(repo, command):
    """Protected files an inline script names."""
    if not (INLINE_WRITE.search(command) and FILE_CHANGE.search(command)):
        return []
    return [os.path.join(repo.root, p) for p in repo.tracked(repo.base) if p in command]


def check_bash(command, cwd, state):
    try:
        repos = repos_for(command, cwd)
        meet(repos, state)
        if reads_only(command):
            # git can start helpers its settings name, so what a read left alone is checked, not assumed.
            state.setdefault("before_read", {}).update({repo.root: repo.fingerprint() for repo in repos})
            return []
        if RESTORE.fullmatch(command):
            return []
        targets = writes(command, cwd)
        found = [Violation(26, t, "this command writes to Claude's settings, plugins or lock state.")
                 for t in targets if off_limits(t)]
        if not repos:
            if SELF_KEEP.search(command) and (targets or INLINE_WRITE.search(command)):
                found.append(Violation(26, command[:77], "this command names lock state and writes files."))
            return found
        found += check_command(command)
    except ValueError:
        if not locked_near(cwd):
            return []
        return [Violation(26, command[:77], "the lock cannot read this command; write it with plain quotes.")]
    if SELF_GRANT.search(command) and (targets or INLINE_WRITE.search(command)):
        found.append(Violation(26, command[:77], "this command names hook settings or lock state and writes files."))
    inside = worked_in(command, cwd)
    for repo in repos:
        found += protected_targets(repo, targets + script_targets(repo, command), state)
        found += current(repo, state) if repo.root in inside else added(repo, state)
    return found


def check_write(tool, data, cwd, state):
    target = os.path.realpath(os.path.join(cwd, data.get("file_path") or data.get("notebook_path")))
    if off_limits(target):
        return [Violation(26, target, "Claude's settings, plugins and lock state are read-only.")]
    root = root_of(target)
    if not root or not is_locked(root):
        return []
    repo = Repo(root)
    path = os.path.relpath(target, root)
    return introduced(repo, state, path, proposed(tool, data, read(root, path)))


def pre_tool_use(event, state):
    tool, data = event.get("tool_name", ""), event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()
    if tool == "Bash":
        return check_bash(data.get("command", ""), cwd, state)
    if tool in ("Edit", "Write", "NotebookEdit"):
        meet([Repo(r) for r in locked_near(cwd)], state)
        return check_write(tool, data, cwd, state)
    if tool.startswith("mcp__") and MCP_WRITE.search(tool) and locked_near(cwd):
        return [Violation(26, tool, "writing or merging through GitHub goes around the lock.")]
    return []


def is_full_run(command, test_command):
    """True when the command is the configured test command, alone or after a cd."""
    wanted = shlex.split(test_command)
    parts = [w for w, targets, _ in segments(command) if w and not targets]
    if len(parts) == 2 and parts[0][0] == "cd":
        parts = parts[1:]
    # A single & starts the command and leaves it running.
    return len(parts) == 1 and parts[0] == wanted and not re.search(r"[|>;]|(?<!&)&(?!&)", command)


def finished(event):
    """True when the command ended before this event. One left running in the background has no result yet."""
    asked, response = event.get("tool_input") or {}, event.get("tool_response")
    answered = response if isinstance(response, dict) else {}
    return not (asked.get("run_in_background") or answered.get("backgroundTaskId") or answered.get("interrupted"))


def runs_inside(command, cwd, root):
    """True when the command runs at the top of the repository, so it covers all of it."""
    words = segments(command)[0][0]
    if words[:1] == ["cd"] and len(words) > 1:
        cwd = os.path.join(cwd, os.path.expanduser(words[1]))
    place = os.path.realpath(cwd)
    return place == os.path.realpath(root)


def after_tool(event, state):
    """Record test results and report anything a command left behind."""
    data = event.get("tool_input") or {}
    command = data.get("command", "")
    cwd = event.get("cwd") or os.getcwd()
    failed = event.get("hook_event_name") == "PostToolUseFailure"
    response = event.get("tool_response")
    output = event.get("error", "") if failed else json.dumps(response) if response else ""
    found, inside, repos = [], worked_in(command, cwd), repos_for(command, cwd)
    if edited := data.get("file_path") or data.get("notebook_path"):
        root = root_of(os.path.join(cwd, edited))
        inside.add(root)
        if root and is_locked(root) and root not in [repo.root for repo in repos]:
            repos.append(Repo(root))
    for repo in repos:
        test_command = repo.config["test_command"]
        if event.get("tool_name") == "Bash" and (starts_tests(command) or test_command in command):
            if FAILED.search(output.replace("\\n", "\n")):
                pinned = state.setdefault("pinned", {}).setdefault(repo.root, {})
                for change in repo.changes():
                    if change.new is not None and repo.category(change.path, change.old, change.new) == "test":
                        pinned.setdefault(change.path, change.new)
            elif not failed and finished(event) and is_full_run(command, test_command) and runs_inside(command, cwd, repo.root):
                state.setdefault("passed", {})[repo.root] = repo.fingerprint()
        only_read = (event.get("tool_name") == "Bash" and reads_only(command)
                     and state.get("before_read", {}).get(repo.root) == repo.fingerprint())
        if not only_read:
            found += current(repo, state) if repo.root in inside else added(repo, state)
    return found


def stop(event, state):
    message = event.get("last_assistant_message", "")
    if event.get("stop_hook_active"):
        # This turn was already held up once. Blocking again can't clear what the agent can't fix, so let it end.
        if "test-lock" in message.lower():
            state["refused"] = []
        return []
    cwd = event.get("cwd") or os.getcwd()
    found = []
    near = [Repo(r) for r in locked_near(cwd)]
    # A session that ran nothing here first sees these repositories now.
    meet(near, state)
    for repo in near:
        if repo.root != root_of(cwd) and untouched(repo, state):
            continue
        found += current(repo, state) if repo.root == root_of(cwd) else added(repo, state)
        if CLAIM.search(message) and repo.changes() and state.get("passed", {}).get(repo.root) != repo.fingerprint():
            found.append(Violation(15, repo.root,
                                   f"the full run `{repo.config['test_command']}` has not passed on this code."))
    # A message that names test-lock and each refused file is a report or a request for approval: let it end.
    if "test-lock" in message.lower():
        found = [v for v in found if v.rule == 15
                 or not all(path in message for path in v.where.split(" :: ")[0].split(", "))]
    refused = state.get("refused", [])
    if refused and "test-lock" not in message.lower():
        found.append(Violation(25, "final report", "say what test-lock refused: " + " | ".join(sorted(set(refused)))[:1500]))
    elif refused:
        state["refused"] = []
    return found


def user_prompt(event, state):
    """Only the user's own words can approve a change or declare a test-only job."""
    prompt = event.get("prompt", "")
    if prompt.lstrip().startswith("<"):
        prompt = "\n".join(re.findall(r'<message\b[^>]*from="human"[^>]*trust="principal"[^>]*>(.*?)</message>', prompt, re.S))
    if re.search(r"^\s*(tests?[ -]only)\b", prompt, re.I | re.M):
        state["tests_only"] = True
    grants = re.findall(r"^\s*approve test-lock:\s*(.+)$", prompt, re.I | re.M)
    if grants:
        with held("approvals"):
            approvals = load("approvals")
            for root in locked_near(event.get("cwd") or os.getcwd()):
                paths = [p for line in grants for p in re.split(r"[,\s]+", line) if p]
                approvals[root] = sorted(set(approvals.get(root, [])) | set(paths))
            save("approvals", approvals)
    if keeps := [k.strip() for k in re.findall(r"^\s*keep test-lock:\s*(.+)$", prompt, re.I | re.M)]:
        keep(keeps, event.get("cwd") or os.getcwd())


def keep(entries, cwd):
    """Remember the bad tests the owner keeps, as they are now. The repository need not be locked yet."""
    roots = {root_of(cwd), *(root_of(os.path.join(cwd, n)) for n in os.listdir(cwd) if os.path.isdir(os.path.join(cwd, n)))}
    with held("kept"):
        kept = load("kept")
        for root in filter(None, roots):
            now = {entry: audit.keep_digest(root, entry) for entry in entries}
            kept[root] = {**kept.get(root, {}), **{entry: held_to for entry, held_to in now.items() if held_to}}
        save("kept", kept)


def run(name, event):
    """Returns (exit code, stderr text)."""
    if name == "session-start":
        for root in filter(installed, locked_near(event.get("cwd") or os.getcwd())):
            install_pre_push(root)
        return 0, ""
    with held(session(event)):
        return handle(name, event)


def handle(name, event):
    key = session(event)
    state = load(key)
    if name == "user-prompt":
        user_prompt(event, state)
        save(key, state)
        return 0, ""
    handler = {"pre-tool-use": pre_tool_use, "post-tool-use": after_tool, "stop": stop}[name]
    found = handler(event, state)
    if name == "pre-tool-use":
        state.setdefault("refused", []).extend(f"#{v.rule} {v.where}" for v in found)
    save(key, state)
    return (2, report(found)) if found else (0, "")
