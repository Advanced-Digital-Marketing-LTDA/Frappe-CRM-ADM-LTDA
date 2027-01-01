"""What each GitHub job records about itself, and the one summary built from those records."""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path

from . import inventory, proof
from .change import Change, touches_code
from .repo import CONFIG, Repo, git, show

# The jobs of one pull request run. Each has to leave a record.
JOBS = ("tests", "merge-tests", "mutation")
# Those that run the base branch's tests as they are.
TESTING = ("tests", "merge-tests")
LOCKFILES = ("Cargo.lock", "Gemfile.lock", "Pipfile.lock", "bun.lock", "composer.lock", "go.sum",
             "package-lock.json", "pnpm-lock.yaml", "poetry.lock", "requirements.txt", "uv.lock", "yarn.lock")
LOCK = Path(__file__).resolve().parent.parent


def now():
    return datetime.now(timezone.utc).isoformat()


def event():
    return json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["pull_request"]


def identity(root):
    """Which run this is, from GitHub's own event and the base branch's config."""
    pull = event()
    base = pull["base"]["sha"]
    return {"repo": os.environ["GITHUB_REPOSITORY"], "base": base, "head": pull["head"]["sha"],
            "tested": os.environ["GITHUB_SHA"],
            "policy": hashlib.sha256((show(root, base, CONFIG) or "").encode()).hexdigest()}


def first_line(command):
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.splitlines()[0]


def digests(root, paths):
    return {p: hashlib.sha256(Path(root, p).read_bytes()).hexdigest() for p in sorted(paths) if Path(root, p).is_file()}


def lockfiles(root):
    return [p for p in git(root, "ls-files", "-z").split("\0") if p.rsplit("/", 1)[-1] in LOCKFILES]


def committed(root):
    """The digests of the lockfiles as git has them. Setup can stage its own, so a run takes these before it."""
    blob = lambda p: subprocess.run(["git", "-C", str(root), "cat-file", "blob", f":{p}"], capture_output=True, check=True)
    return {p: hashlib.sha256(blob(p).stdout).hexdigest() for p in sorted(lockfiles(root))}


def environment(root, config):
    """Tool versions, and the digests of lockfiles and built files. Taken after setup and before the change's tests
    run, so they cannot steer it."""
    tools ={"python": platform.python_version(), "os": platform.platform(), "git": first_line(["git", "--version"]),
             "test-lock": first_line(["git", "-C", str(LOCK), "rev-parse", "HEAD"]),
             **{tool: first_line([tool, "--version"]) for tool in config.get("tools", [])}}
    return {"tools": tools, "lockfiles": digests(root, lockfiles(root)), "committed": committed(root),
            "built": artifacts(root, config.get("artifacts", []))}


def matching(root, patterns):
    """The files, below root, whose path one of these globs covers."""
    if not patterns:
        return []
    below = (str(p.relative_to(root)) for p in Path(root).rglob("*") if p.is_file())
    return sorted(p for p in below if any(fnmatch(p, pattern) for pattern in patterns))


def artifacts(root, patterns):
    return digests(root, matching(root, patterns))


def built_gaps(job, patterns, before, after):
    """Declared files that setup did not build, and those that changed while the tests ran on them."""
    gaps = [{"kind": "missing built file", "id": pattern} for pattern in patterns
            if not any(fnmatch(p, pattern) for p in before)]
    if job in TESTING:
        gaps += [{"kind": "changed built file", "id": p} for p in sorted(before.keys() | after.keys())
                 if before.get(p) != after.get(p)]
    return gaps


def listing(root, commit):
    """Every test in a commit."""
    repo = Repo(root, base=commit)
    files = {p: show(root, commit, p) for p in repo.tracked(commit) if inventory.wanted(p)}
    return inventory.listing(files, repo.judge_globs)


def drop_reports(root, config):
    """Remove the test reports that are there before the tests run."""
    for path in matching(root, config.get("junit", [])):
        Path(root, path).unlink()


def test_rows(root, commit, config):
    """(one row for each test the runner reported, what in its reports could not be read)."""
    rows, gaps = [], []
    for path in matching(root, config["junit"]):
        try:
            rows += inventory.cases(Path(root, path).read_text(errors="replace"))
        except ValueError:
            gaps.append({"kind": "unreadable test report", "id": path})
    if gaps:
        return [], gaps
    if not rows:
        return [], [{"kind": "no test report", "id": pattern} for pattern in config["junit"]]
    return inventory.compare(listing(root, commit), rows, root)


def clear(folder, job):
    """The job's own empty folder. Nothing the change's code left anywhere in the evidence is kept but what
    the plan of breaks and their results need."""
    folder = Path(folder)
    # The name comes from the fixed list, never from the argument itself. Any other name is refused.
    own = folder / JOBS[JOBS.index(job)]
    kept = {name: (own / name).read_text() for name in ("breaks.json", "faults.json")
            if (own / name).is_file() and not (own / name).is_symlink()}
    if folder.exists():
        shutil.rmtree(folder)
    own.mkdir(parents=True)
    for name, text in kept.items():
        (own / name).write_text(proof.scrub(text))
    return own


def record(folder, root, job, run_identity, config, taken, started, code, output, base=None):
    """Write the job's report, and the end of its output when it failed.

    `base` is the commit whose tests ran, where that is not the one GitHub's event names."""
    own = clear(folder, job)
    base = base or run_identity["base"]
    built = artifacts(root, config.get("artifacts", []))
    times = {"started": started, "ended": now()}
    results = [{"test": job, "attempts": [{"status": "failed" if code else "passed", **times}]}]
    gaps = built_gaps(job, config.get("artifacts", []), taken["built"], built)
    if job in TESTING and "junit" in config:
        rows, unread = test_rows(root, base, config)
        gaps += unread
        results += [{"test": row["test"], "attempts": [{"status": s, **times} for s in row["statuses"]]} for row in rows]
    # The job's failure already decides. What a run cut short left behind says nothing more.
    report = {"job": job, "shard": 1, **run_identity, "tools": taken["tools"], "digests": taken["lockfiles"],
              "committed": taken["committed"], "files": {**taken["lockfiles"], **built}, "tests_of": base,
              "gaps": [] if code else gaps, "results": results}
    (own / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    if code:
        (own / "trace.txt").write_text(proof.scrub(output))


def load(path, missing):
    return json.loads(path.read_text()) if path.is_file() else missing


def changed_code(root, base, head):
    """True when the pull request changes product code."""
    repo, start = Repo(root, base=base, head=head), git(root, "merge-base", base, head).strip()
    return any(touches_code(Change(p, show(root, start, p), show(root, head, p)), repo.judge_globs)
               for p in repo.changed_paths(start))


def planned(root, reports, config):
    """({job: what it had to report}, what cannot be asked for). Each test is asked for once every job passed:
    a job that failed or left no record has already decided the verdict."""
    jobs = {job: {"shards": 1, "tests": [job], "may_be_empty": False} for job in JOBS}
    whole = len(reports) == len(JOBS) and all(r["results"][0]["attempts"][-1]["status"] == "passed" for r in reports)
    gaps = [{"kind": "not set", "id": "junit"}] if whole and "junit" not in config else []
    for report in reports:
        spec = jobs[report["job"]]
        spec["digests"] = report["committed"]
        unread = any(g["kind"] in ("no test report", "unreadable test report") for g in report["gaps"])
        if whole and report["job"] in TESTING and not unread and "junit" in config:
            listed = listing(root, report["tests_of"])
            spec["tests"] += listed.tests
            gaps += [g for p in listed.unread if (g := {"kind": "unlisted test", "id": p}) not in gaps]
        elif not whole:
            spec["tests"] += [row["test"] for row in report["results"][1:]]
    return jobs, gaps, whole


def summarize(root, folder):
    """Judge one run from the records its jobs left. Returns the exit code."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    run_identity = identity(root)
    config = json.loads(show(root, run_identity["base"], CONFIG))
    mutation = folder / "mutation"
    ids = load(mutation / "breaks.json", {"ids": []})["ids"]
    faults = load(mutation / "faults.json", None)
    reports = [json.loads((folder / job / "report.json").read_text())
               for job in JOBS if (folder / job / "report.json").is_file()]
    jobs, gaps, whole = planned(root, reports, config)
    # The goal, and whether breaks are needed at all, are never the mutation command's to say.
    needed = whole and changed_code(root, run_identity["base"], run_identity["head"])
    if "min_score" not in config and (needed or ids):
        # This alone makes the run INCOMPLETE. The number below only fills the plan.
        gaps.append({"kind": "not set", "id": "min_score"})
    breaks = {"ids": ids, "min_score": config.get("min_score", 1.0), "may_be_empty": not needed}
    plan = {"format": proof.FORMAT, **run_identity, "planned_at": event()["updated_at"], "digests": {},
            "jobs": jobs, "gaps": gaps, "breaks": breaks, "exceptions": config.get("exceptions", [])}
    records = {"plan": plan, "executed": {"reports": reports}}
    if faults is not None:
        records["faults"] = {**faults, **run_identity}
    for name, data in records.items():
        (folder / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n")
    summary = proof.check(folder)
    text = markdown(summary)
    print(text, file=sys.stderr)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as handle:
        handle.write(text)
    return 0 if summary["verdict"] in ("PASS", "N/A") else 1


def markdown(summary):
    problems = summary["problems"]
    rows = [("Planned tests", summary.get("planned")), ("Completed tests", summary.get("completed")),
            ("Missing", sum(p["kind"].startswith("missing") for p in problems)),
            ("Repeated", sum(p["kind"].startswith("repeated") for p in problems)),
            ("Skipped", summary.get("skipped", 0)), ("First-try failures", summary.get("first_try_failures", 0)),
            ("Passed on retry", summary.get("passed_on_retry", 0)), ("Breaks not caught", summary.get("survived", 0)),
            ("Breaks timed out", summary.get("break_timeout", 0)), ("Seconds", round(summary.get("seconds", 0)))]
    lines = [f"## test-lock: {summary['verdict']}", "", "| Measure | Value |", "| --- | --- |"]
    lines += [f"| {name} | {value} |" for name, value in rows]
    lines += [""] + [f"- {p['kind']}: {p['id']}" for p in problems]
    return proof.scrub("\n".join(lines) + "\n")
