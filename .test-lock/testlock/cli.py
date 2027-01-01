"""Commands: hook <event>, check, ci <job>, cases, proof, summary, watch, pre-push, guard, audit, install."""
import argparse
import json
import os
import sys
import tempfile

from . import audit, ci, evidence, guard, hooks, install, proof, watch
from .catalog import report
from .repo import CONFIG, Repo, git


def scratch():
    """The temporary folders, the only places a job's own records and cases live."""
    return [tempfile.gettempdir(), os.environ.get("RUNNER_TEMP")]


def within(folder, roots, itself=False):
    """The real path of a folder named on the command line, which has to be below one of these roots.

    An agent can write the argument, and some commands empty the folder or change its permissions."""
    real = os.path.realpath(folder)
    for root in (os.path.realpath(r) for r in roots if r):
        if real.startswith(os.path.join(root, "")) or itself and real == root:
            return real
    sys.exit(f"test-lock: {folder} is outside the folders this command may use.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="test-lock")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("hook").add_argument(
        "event", choices=["session-start", "user-prompt", "pre-tool-use", "post-tool-use", "stop"])
    checking = commands.add_parser("check")
    checking.add_argument("--repo", default=".")
    checking.add_argument("--base", required=True)
    checking.add_argument("--head", required=True)
    running = commands.add_parser("ci")
    running.add_argument("job", choices=evidence.JOBS)
    running.add_argument("--base", required=True)
    running.add_argument("--evidence", help="folder that receives this job's record")
    private = commands.add_parser("cases")
    private.add_argument("--base", required=True)
    private.add_argument("--head", required=True)
    private.add_argument("--cases", required=True, help="directory holding the private cases")
    proving = commands.add_parser("proof")
    proving.add_argument("directory", help="folder holding plan.json, executed.json and faults.json")
    proving.add_argument("--base", help="commit the base branch is at now")
    proving.add_argument("--head", help="commit the change is at now")
    commands.add_parser("summary").add_argument("--evidence", required=True, help="folder holding the jobs' records")
    commands.add_parser("watch")
    commands.add_parser("pre-push")
    commands.add_parser("guard")
    install.arguments(commands.add_parser("install"))
    auditing = commands.add_parser("audit")
    auditing.add_argument("repo", nargs="?", default=".")
    auditing.add_argument("--test", help="command that runs every test, when the repository has no config")
    auditing.add_argument("--junit", action="append", default=[], help="glob of the JUnit reports the test command writes")
    auditing.add_argument("--judge", action="append", default=[], help="glob of another file that decides what passes")
    either = auditing.add_mutually_exclusive_group()
    either.add_argument("--open", action="store_true", help="list the bad tests in a pull request that unlocks them")
    either.add_argument("--relock", action="store_true", help="lock the files again whose listed tests are all fixed")
    args = parser.parse_args(argv)

    if args.command == "hook":
        code, text = hooks.run(args.event, json.load(sys.stdin))
        if text:
            print(text, file=sys.stderr)
        return code
    if args.command == "check":
        root = os.path.abspath(args.repo)
        base = git(root, "merge-base", args.base, args.head).strip()
        found = Repo(root, base=base, head=args.head).violations()
        print(report(found) if found else "test-lock: no weakened or fake tests found.")
        return 1 if found else 0
    if args.command == "proof":
        folder = within(args.directory, [os.getcwd(), *scratch()], itself=True)
        summary = proof.check(folder, args.base, args.head)
        print(f"test-lock: {summary['verdict']}", file=sys.stderr)
        for problem in summary["problems"]:
            print(f"  {problem['kind']}: {problem['id']}", file=sys.stderr)
        return 0 if summary["verdict"] in ("PASS", "N/A") else 1
    if args.command == "install":
        return install.run(args, hooks.state_dir(), hooks.load("kept"))
    if args.command == "audit":
        return audit.main(args, hooks.state_dir(), hooks.load("kept"))
    root = git(".", "rev-parse", "--show-toplevel").strip()
    if args.command == "ci":
        folder = within(args.evidence, scratch()) if args.evidence else None
        return ci.run(args.job, root, args.base, folder)
    if args.command == "summary":
        return evidence.summarize(root, within(args.evidence, scratch()))
    if args.command == "watch":
        with open(os.path.join(root, CONFIG)) as handle:
            return watch.run(json.load(handle))
    if args.command == "cases":
        return ci.cases(root, args.base, args.head, within(args.cases, scratch()))
    if args.command == "guard":
        if not guard.installed(root):
            print("test-lock: this repository has no .test-lock/run.py. Run install first.", file=sys.stderr)
            return 1
        guard.install_pre_push(root)
        return 0
    return guard.pre_push(root, sys.stdin.read(), approved=hooks.approved_for(root))
