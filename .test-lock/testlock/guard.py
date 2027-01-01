"""Git's own pre-push hook: it stops a push from any agent or person."""
import os
import subprocess
import sys

from .audit import rewrites
from .catalog import report
from .repo import Repo, git

MARKER = "# test-lock"


def installed(root):
    """The hook runs the repository's own copy of the lock, which `install` writes."""
    return os.path.isfile(os.path.join(root, ".test-lock", "run.py"))


# Runs the lock's own copy. A tree without one may push only when neither it nor what it pushes ever held the lock,
# so a commit that deletes the lock is refused. git is asked for the whole history, and a failure to answer refuses too.
HOOK = f"""#!/bin/sh
{MARKER}
refs=$(cat)
run="$(git rev-parse --show-toplevel)/.test-lock/run.py"
if [ -f "$run" ]; then
  printf "%s\\n" "$refs" | python3 -I "$run" pre-push || exit 1
else
  tips=$(printf "%s\\n" "$refs" | while read -r ref tip rest; do case "$tip" in *[!0]*) echo "$tip" ;; esac; done)
  held=$(git --no-replace-objects rev-list -n 1 --full-history HEAD $tips -- .test-lock) || exit 1
  if [ -n "$held" ]; then
    echo "test-lock #26: .test-lock/run.py is missing from a repository that has had the lock. Put it back to push." >&2
    exit 1
  fi
fi
"""


def install_pre_push(root):
    """Install the hook, or bring an older one of ours up to date, keeping one the repository already had."""
    hooks = os.path.join(root, git(root, "rev-parse", "--git-path", "hooks").strip())
    path, kept = os.path.join(hooks, "pre-push"), os.path.join(hooks, "pre-push.before-test-lock")
    if os.path.exists(path):
        with open(path, "rb") as handle:
            ours = MARKER.encode() in handle.read()
        if not ours:
            os.replace(path, kept)
    os.makedirs(hooks, exist_ok=True)
    with open(path, "w") as handle:
        handle.write(HOOK + f'if [ -x "{kept}" ]; then printf "%s\\n" "$refs" | "{kept}" "$@"; fi\n')
    os.chmod(path, 0o755)


def pre_push(root, lines, approved=()):
    """Exit code for a push: the change check, then the full tests, then the mutation tests."""
    tips = [line.split()[1] for line in lines.splitlines() if line.strip() and line.split()[1].strip("0")]
    if not tips:
        return 0
    for tip in tips:
        base = git(root, "merge-base", tip, f"origin/{Repo(root).config['base_branch']}").strip()
        found = Repo(root, base=base, head=tip).violations(approved=approved)
        if found:
            print(report(found), file=sys.stderr)
            return 1
    head = git(root, "rev-parse", "HEAD").strip()
    commits = {git(root, "rev-parse", f"{tip}^{{commit}}").strip() for tip in tips}
    if git(root, "status", "--porcelain").strip() or commits != {head}:
        print("test-lock #15: push the checked-out commit with a clean tree, so the tests run on what you push.",
              file=sys.stderr)
        return 1
    config = Repo(root).config
    for name in ("test_command", "mutation_command"):
        print(f"test-lock: running {config[name]}", file=sys.stderr)
        code = subprocess.run(config[name], shell=True, cwd=root, stdin=subprocess.DEVNULL,
                              env={**os.environ, "TEST_LOCK_BASE": base}).returncode
        if code:
            print(f"test-lock: {config[name]} failed, so the push is refused.", file=sys.stderr)
            return code
    if found := rewrites(root, base):
        print(report(found), file=sys.stderr)
        return 1
    return 0
