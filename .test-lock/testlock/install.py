"""Set the lock up in a repository."""
import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

from . import audit
from .code import kind_of
from .guard import install_pre_push
from .paths import CHECK_SCRIPT
from .repo import LIST, command_files, git, opened_in

PLUGIN = Path(__file__).resolve().parent.parent
TEMPLATES = PLUGIN / "templates"
START, END = "<!-- test-lock:start -->", "<!-- test-lock:end -->"
LOCKED_PATHS = [".test-lock/*.json", ".test-lock/run.py", ".test-lock/testlock/**", ".test-lock/templates/**",
                ".github/**", ".claude/settings.json", ".claude/settings.local.json"]
OWNED = ["/.test-lock/", "/.github/", "/.claude/", "/AGENTS.md"]
# The step that checks the lock out in a job of the workflow templates, and the ref of the latest release of it.
TOOL_CHECKOUT = re.compile(r"^      - uses: actions/checkout@.*\n        with:\n"
                           r"          repository: Advanced-Digital-Marketing-LTDA/test-lock\n", re.M)
LATEST_RELEASE = "refs/tags/${{ steps.release.outputs.tag }}"


def arguments(parser):
    parser.add_argument("repo")
    parser.add_argument("--base", required=True, help="branch that pull requests merge into")
    parser.add_argument("--test", required=True, help="command that runs every test")
    parser.add_argument("--mutation", required=True,
                        help="command that mutation tests the code changed since $TEST_LOCK_BASE and fails on survivors")
    parser.add_argument("--setup", help="command that installs what the tests need on a GitHub runner")
    parser.add_argument("--judge", action="append", default=[], help="glob of another file that decides what passes")
    parser.add_argument("--owner", required=True, help="GitHub login that must approve lock and test changes")
    parser.add_argument("--pin", type=commit,
                        help="commit of the test-lock repository that the GitHub jobs are held on; "
                             "without it they run its latest release")
    parser.add_argument("--cases", type=repository_commit,
                        help="private acceptance cases, as owner/repository@commit")
    parser.add_argument("--cases-command", help="command that runs the cases in $TEST_LOCK_CASES")
    parser.add_argument("--tool", action="append", default=[], help="tool whose --version each job records")
    parser.add_argument("--artifact", action="append", default=[],
                        help="glob of files that setup builds and the tests must not change")
    parser.add_argument("--junit", action="append", default=[], help="glob of the JUnit reports the test command writes")
    parser.add_argument("--min-score", type=share, help="share of the breaks the tests must catch, above 0 and up to 1")
    parser.add_argument("--watch", action="append", default=[], type=limit,
                        help="scheduled workflow file and the hours it may be silent, as nightly.yml=36")


def share(text):
    if not 0 < float(text) <= 1:
        raise argparse.ArgumentTypeError("give a share above 0 and up to 1, as 0.8")
    return float(text)


def limit(text):
    match = re.fullmatch(r"([\w.-]+\.ya?ml)=([1-9]\d*)", text)
    if not match:
        raise argparse.ArgumentTypeError("give it as workflow.yml=hours")
    return match[1], int(match[2])


def commit(text):
    if not re.fullmatch(r"[0-9a-f]{40}", text):
        raise argparse.ArgumentTypeError("give a full 40 character commit, not a branch or tag")
    return text


def repository_commit(text):
    name, _, sha = text.partition("@")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
        raise argparse.ArgumentTypeError("give the cases as owner/repository@commit")
    return name, commit(sha)


def settings(existing, frozen):
    """Deny rules and sandbox, merged into the repository's settings."""
    data = dict(existing)
    permissions = data.setdefault("permissions", {})
    deny = [f"Edit(/{p})" for p in LOCKED_PATHS + frozen]
    permissions["deny"] = sorted(set(permissions.get("deny", [])) | set(deny))
    sandbox = data.setdefault("sandbox", {})
    sandbox["enabled"] = True
    sandbox["allowUnsandboxedCommands"] = False
    files = sandbox.setdefault("filesystem", {})
    files["denyWrite"] = sorted(set(files.get("denyWrite", [])) | {f"./{p.removesuffix('/**')}" for p in LOCKED_PATHS + frozen if "*.json" not in p})
    return data


def section(existing, text):
    block = f"{START}\n{text.strip()}\n{END}\n"
    if START in existing:
        return existing[:existing.index(START)] + block + existing[existing.index(END) + len(END):].lstrip("\n")
    return existing.rstrip("\n") + ("\n\n" if existing.strip() else "") + block


def write(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def read(root, path):
    target = root / path
    return target.read_text() if target.exists() else ""


def run(args, state, kept):
    if bool(args.cases) != bool(args.cases_command):
        print("test-lock: --cases and --cases-command go together.", file=sys.stderr)
        return 2
    root = Path(git(os.path.abspath(args.repo), "rev-parse", "--show-toplevel").strip())
    if not audit.gate(args, str(root), state, kept):
        return 1
    write(root, ".test-lock/config.json", json.dumps(
        {"base_branch": args.base, "test_command": args.test, "mutation_command": args.mutation,
         "judge_globs": args.judge, **({"setup_command": args.setup} if args.setup else {}),
         **({"cases_command": args.cases_command} if args.cases else {}),
         **({"tools": args.tool} if args.tool else {}), **({"artifacts": args.artifact} if args.artifact else {}),
         **({"junit": args.junit} if args.junit else {}),
         **({"min_score": args.min_score} if args.min_score else {}),
         **({"watch": dict(args.watch)} if args.watch else {})}, indent=2) + "\n")
    skip = shutil.ignore_patterns("__pycache__")
    for name in ("testlock", "templates"):
        shutil.copytree(PLUGIN / name, root / ".test-lock" / name, dirs_exist_ok=True, ignore=skip)
    shutil.copy(PLUGIN / "run.py", root / ".test-lock" / "run.py")
    write(root, ".test-lock/rules/README.md", (TEMPLATES / "rules.md").read_text())
    workflows = {"test-lock.yml": "workflow.yml", "test-lock-run.yml": "run.yml"}
    values = {"TEST_LOCK_COMMIT": args.pin or LATEST_RELEASE}
    if args.cases:
        workflows["test-lock-cases.yml"] = "cases.yml"
        values["CASES_REPOSITORY"], values["CASES_COMMIT"] = args.cases
    if args.watch:
        workflows["test-lock-watch.yml"] = "watch.yml"
    for name, template in workflows.items():
        text = (TEMPLATES / template).read_text()
        if not args.pin:
            text = TOOL_CHECKOUT.sub(lambda checkout: (TEMPLATES / "release.yml").read_text() + checkout[0], text)
        for key, value in values.items():
            text = text.replace(key, value)
        write(root, f".github/workflows/{name}", text)
    write(root, "AGENTS.md", section(read(root, "AGENTS.md"), (TEMPLATES / "agents.md").read_text()))
    tracked = git(str(root), "ls-files", "-z").split("\0")
    judge = tuple(args.judge) + command_files(json.loads(read(root, ".test-lock/config.json")), set(tracked))
    texts = {p: read(root, p) if CHECK_SCRIPT.match(p) else None for p in tracked if p}
    frozen = [p for p, text in texts.items() if kind_of(p, text, judge) in ("test", "snapshot", "judge")]
    # The tests that the owner opened for fixing stay open.
    opened = opened_in(json.loads(read(root, LIST) or '{"tests": []}')["tests"], lambda p: read(root, p) or None)
    frozen = [p for p in frozen if p not in opened]
    existing = json.loads(read(root, ".claude/settings.json") or "{}")
    write(root, ".claude/settings.json", json.dumps(settings(existing, frozen), indent=2) + "\n")
    owners = "".join(f"{p} @{args.owner}\n" for p in OWNED)
    current = read(root, ".github/CODEOWNERS")
    write(root, ".github/CODEOWNERS", current + "".join(
        line for line in owners.splitlines(keepends=True) if line not in current))
    install_pre_push(str(root))
    print(f"test-lock installed in {root}. Commit these files and open a pull request.")
    return 0
