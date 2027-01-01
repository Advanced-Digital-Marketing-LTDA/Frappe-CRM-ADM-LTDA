"""A daily look at the scheduled workflows: one issue for each failing job and each run that did not happen."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

LABEL = "test-lock"
FAILED = ("failure", "timed_out", "startup_failure")


def github(method, path, body=None):
    done = subprocess.run(["gh", "api", "-X", method, path, *(["--input", "-"] if body else [])],
                          input=json.dumps(body) if body else None, capture_output=True, text=True, check=True)
    return json.loads(done.stdout) if done.stdout else None


def watch(api, repo, branch, limits, moment):
    """Open and close issues to match the latest runs. `limits` maps a workflow file to the hours it may be silent.
    Returns one line per workflow with its last run."""
    found = api("GET", f"repos/{repo}/issues?state=open&labels={LABEL}&per_page=100")
    issues = {i["title"]: i for i in found}
    lines = []

    def bad(title, detail):
        if title not in issues:
            issues[title] = api("POST", f"repos/{repo}/issues", {"title": title, "body": detail, "labels": [LABEL]})

    def good(title, run):
        # Only a run newer than the issue can close it.
        issue = issues.get(title)
        if issue and at(run["updated_at"]) > at(issue["created_at"]):
            api("PATCH", f"repos/{repo}/issues/{issue['number']}", {"state": "closed"})
            del issues[title]

    for workflow, hours in limits.items():
        runs = api("GET", f"repos/{repo}/actions/workflows/{workflow}/runs?branch={branch}&status=completed&per_page=30")
        runs = [r for r in runs["workflow_runs"] if r["conclusion"] in ("success", *FAILED)]
        last = max(runs, key=lambda r: at(r["updated_at"]), default=None)
        missing = f"{LABEL}: {workflow} has not run in {hours} hours"
        lines.append(f"{workflow}: {last['conclusion']} at {last['updated_at']}" if last else f"{workflow}: never ran")
        if not last or moment - at(last["updated_at"]) > timedelta(hours=hours):
            bad(missing, lines[-1])
        else:
            good(missing, last)
        if not last:
            continue
        for job in api("GET", f"repos/{repo}/actions/runs/{last['id']}/jobs?per_page=100")["jobs"]:
            failing = f"{LABEL}: {workflow} job {job['name']} is failing"
            if job["conclusion"] in FAILED:
                bad(failing, job["html_url"])
            elif job["conclusion"] == "success":
                good(failing, last)
    return lines


def at(text):
    return datetime.fromisoformat(text)


def run(config):
    lines = watch(github, os.environ["GITHUB_REPOSITORY"], config["base_branch"], config["watch"],
                  datetime.now(timezone.utc))
    text = "## test-lock: last runs\n\n" + "".join(f"- {line}\n" for line in lines)
    print(text, file=sys.stderr)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as handle:
        handle.write(text)
    return 0
