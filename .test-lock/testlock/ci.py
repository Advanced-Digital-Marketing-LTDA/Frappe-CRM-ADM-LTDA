"""The GitHub jobs that run a pull request's code: the base branch's tests, mutation tests and private cases."""
import json
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile

from . import evidence
from .audit import rewrites
from .catalog import report
from .code import kind_of
from .paths import CHECK_SCRIPT, category
from .repo import CONFIG, checked_ref, command_files, git, read, show

# What decides whether a change passes. Inline tests in product files are guarded by the change check instead.
DECIDES = ("test", "case", "snapshot", "judge")
# How much of a failed job's output is kept.
TAIL = 64 * 1024


def restore(root, base, judge_globs, kinds):
    """Put the base branch's files of these kinds over the checked-out change."""
    def named(*args):
        return set(filter(None, git(root, *args).split("\0")))

    kept = named("ls-tree", "-r", "-z", "--name-only", checked_ref(base))
    old = {p for p in kept if kind_of(p, show(root, base, p) if CHECK_SCRIPT.match(p) else None, judge_globs) in kinds}
    if brought := {p for p in named("ls-files", "-z") - kept
                   if kind_of(p, read(root, p) if CHECK_SCRIPT.match(p) else None, judge_globs) in kinds}:
        git(root, "rm", "-q", "-f", "--", *sorted(brought))
    if old:
        git(root, "checkout", base, "--", *sorted(old))


def boxed(command, uid, gid, home, offline):
    """The command line that runs `command` in its own process space, as one user with no other groups and no way
    back to root. Offline, only loopback exists. Everything it starts dies with it."""
    drop = shlex.join(["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "--no-new-privs",
                       "sh", "-c", command])
    network, up = (["--net"], "ip link set lo up && ") if offline else ([], "")
    return ["sudo", "-n", "-E", "env", f"PATH={os.environ['PATH']}", f"HOME={home}", "unshare", "--pid", "--fork",
            "--kill-child", "--mount-proc", *network, "sh", "-c", f"{up}exec {drop}"]


def base_config(root, base):
    text = show(root, base, CONFIG)
    if text is None:
        print(f"test-lock: the base branch has no {CONFIG}; merge the installation first.", file=sys.stderr)
        return None
    return json.loads(text)


def execute(command, root, env):
    """Run a command, show its output as it comes and return its exit code and the end of that output."""
    tail = ""
    with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as process:
        for line in process.stdout:
            sys.stdout.write(line)
            tail = (tail + line)[-TAIL:]
    return process.returncode, tail


def listed(root, ref):
    return set(filter(None, git(root, "ls-tree", "-r", "-z", "--name-only", checked_ref(ref)).split("\0")))


def judges(root, base, config):
    """The config's globs, and every script of the base branch that its commands call."""
    return tuple(config["judge_globs"]) + command_files(config, listed(root, base))


def export(root, ref, tree, index, paths=()):
    """Write a commit's files, or only the given ones, into a plain folder, over what is there.

    Not `git archive`, which lets the change leave files out with export-ignore."""
    env = {**os.environ, "GIT_INDEX_FILE": index}
    for command in (["read-tree", checked_ref(ref)],
                    ["checkout-index", "-f", f"--prefix={tree}{os.sep}", *(["--", *paths] if paths else ["-a"])]):
        subprocess.run(["git", "-C", root, *command], env=env, check=True)


def offline_argv(command, seconds):
    """How a run on broken code starts: boxed like every other, and stopped from inside, where root is not needed."""
    if seconds is not None:
        command = shlex.join(["timeout", "--kill-after=5", str(int(seconds)), "sh", "-c", command])
    return boxed(command, os.getuid(), os.getgid(), os.environ["HOME"], offline=True)


def run(job, root, base, folder=None):
    """Exit code of one job. Commands come from the base branch's config, never from the change.

    Setup downloads what the tests need. The tests and mutation tests then run with no network."""
    config = base_config(root, base)
    if config is None:
        return 1
    judge_globs = judges(root, base, config)
    # Mutation runs the change's new tests, with the base branch's scripts and settings.
    restore(root, base, judge_globs, ("judge",) if job == "mutation" else DECIDES)
    names = ["mutation_command" if job == "mutation" else "test_command"]
    if "setup_command" in config:
        names.insert(0, "setup_command")
    env = {**os.environ, "TEST_LOCK_BASE": base}
    if folder:
        run_identity, started = evidence.identity(root), evidence.now()
        env["TEST_LOCK_EVIDENCE"] = str(evidence.clear(folder, job))
        agreed = evidence.committed(root)
    code, output, taken = 0, "", None
    for name in names:
        offline = name != "setup_command"
        if folder and offline:
            taken = {**evidence.environment(root, config), "committed": agreed}
            evidence.drop_reports(root, config)
        print(f"test-lock: running {config[name]}", file=sys.stderr, flush=True)
        command = (boxed(config[name], os.getuid(), os.getgid(), os.environ["HOME"], offline=True) if offline
                   else ["sh", "-c", config[name]])
        code, output = execute(command, root, env)
        if code:
            print(f"test-lock: {config[name]} failed.", file=sys.stderr)
            break
    if job == "mutation" and not code and (found := rewrites(root, base, offline_argv)):
        print(output := report(found), file=sys.stderr)
        code = 1
    if folder:
        # A failed setup never reached the tests, so nothing has taken the versions yet.
        taken = taken or {**evidence.environment(root, config), "committed": agreed}
        evidence.record(folder, root, job, run_identity, config, taken, started, code, output,
                        base=git(root, "rev-parse", checked_ref(base)).strip())
    return code


def cases(root, base, head, directory):
    """Run the private cases against a change, as a user that can write neither the repository nor this lock.

    The change's setup has a network but the cases are not there yet. The cases then run with no network, and
    nothing they print is shown, so the only thing that leaves the job is pass or fail."""
    config = base_config(root, base)
    if config is None:
        return 1
    os.chmod(directory, 0o700)
    nobody = pwd.getpwnam("nobody")
    work = tempfile.mkdtemp()
    try:
        os.chmod(work, 0o755)
        tree, home, private = (os.path.join(work, name) for name in ("tree", "home", "cases"))
        for path in (tree, home):
            os.mkdir(path)
        index = os.path.join(work, "index")
        export(root, head, tree, index)
        # The change's product code, run by the base branch's copy of the scripts the commands call.
        globs = judges(root, base, config)
        kept, brought = ({p for p in listed(root, ref) if category(p, globs) == "judge"} for ref in (base, head))
        for path in brought - kept:
            os.remove(os.path.join(tree, path))
        if kept:
            export(root, base, tree, index, sorted(kept))
        subprocess.run(["sudo", "-n", "chown", "-R", f"{nobody.pw_uid}:{nobody.pw_gid}", tree, home], check=True)

        def as_nobody(name, offline, **output):
            return subprocess.run(boxed(config[name], nobody.pw_uid, nobody.pw_gid, home, offline), cwd=tree,
                                  stdin=subprocess.DEVNULL, env={**os.environ, "TEST_LOCK_CASES": private},
                                  **output).returncode

        if "setup_command" in config:
            code = as_nobody("setup_command", offline=False)
            if code:
                print("test-lock: setup failed.", file=sys.stderr)
                return code
        shutil.copytree(directory, private, ignore=shutil.ignore_patterns(".git"))
        subprocess.run(["chmod", "-R", "a+rX", private], check=True)
        code = as_nobody("cases_command", offline=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"test-lock: the private cases {'failed' if code else 'passed'}.", file=sys.stderr)
        return code
    finally:
        subprocess.run(["sudo", "-n", "rm", "-rf", work], check=True)
