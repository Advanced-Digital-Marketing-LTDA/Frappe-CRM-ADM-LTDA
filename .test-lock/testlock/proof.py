"""The proof format: what a run had to do, what it did, and the one verdict on it. See PROOF.md."""
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

FORMAT = 1
IDENTITY = ("repo", "base", "head", "tested", "policy")
STATUSES = ("passed", "failed", "skipped", "timeout", "error")
OUTCOMES = ("caught", "survived", "timeout", "build_error", "invalid")
FILES = ("plan", "executed", "faults")

SECRETS = [re.compile(p, flags) for p, flags in (
    (r"[\w.+-]+@[\w-]+(\.[\w-]+)+", 0),
    (r"\b(gh[pousr]_|github_pat_)\w{16,}", 0),
    (r"\bsk-[\w-]{16,}", 0),
    (r"\bAKIA[0-9A-Z]{16}\b", 0),
    (r"\beyJ[\w-]+\.[\w-]+\.[\w-]+", 0),
    (r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)", 0),
    (r"\b(bearer|basic)\s+[\w+/=.-]{16,}", re.I),
    (r"(?<![a-z])(token|secret|password|passwd|api[_-]?key|session([_-]?id)?|cookie)[\"']?\s*[=:]\s*[\"']?[^\s\"',;]+", re.I),
)]


def scrub(text):
    """The text with tokens and email addresses removed."""
    for pattern in SECRETS:
        text = pattern.sub("[removed]", text)
    return text


def moment(text):
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        raise ValueError(f"{text} has no time zone")
    return value


class _Verdict:
    def __init__(self, plan):
        self.plan = plan
        self.start = moment(plan["planned_at"])
        self.broken, self.failed = [], []
        self.counts = Counter()
        self.seconds = 0.0
        day = self.start.date()
        # An exception allows something only while it has a reason, an owner and an end date that has not passed.
        self.excepted = {e["id"] for e in plan["exceptions"]
                         if e["reason"] and e["owner"] and datetime.strptime(e["until"], "%Y-%m-%d").date() >= day}

    def evidence(self, kind, what):
        self.broken.append({"kind": kind, "id": what})

    def fault(self, kind, what):
        if what not in self.excepted:
            self.failed.append({"kind": kind, "id": what})

    def identity(self, record, where):
        for key in IDENTITY:
            if record[key] != self.plan[key]:
                self.evidence(f"mismatched {key}", where)

    def timing(self, row, where):
        started, ended = moment(row["started"]), moment(row["ended"])
        if started < self.start or ended < started:
            self.evidence("old timestamp", where)
        self.seconds += (ended - started).total_seconds()

    def gaps(self, rows):
        """What trusted code could not check, unless the owner excepted it."""
        for row in rows:
            if row["id"] not in self.excepted:
                self.evidence(row["kind"], row["id"])

    def tests(self, reports):
        jobs = self.plan["jobs"]
        self.gaps(self.plan.get("gaps", []))
        shards = Counter((r["job"], r["shard"]) for r in reports)
        planned = {(job, shard) for job, spec in jobs.items() for shard in range(1, spec["shards"] + 1)}
        for key in shards.keys() - planned:
            self.evidence("unexpected report", "%s %s" % key)
        for key in planned - shards.keys():
            self.evidence("missing shard", "%s %s" % key)
        for key, times in shards.items():
            if times > 1:
                self.evidence("repeated shard", "%s %s" % key)
        done = Counter()
        for report in reports:
            job, where = report["job"], f"{report['job']} {report['shard']}"
            self.identity(report, where)
            if not report["tools"]:
                self.evidence("no tool versions", where)
            if report["digests"] != jobs.get(job, {}).get("digests", self.plan["digests"]):
                self.evidence("mismatched digests", where)
            self.gaps(report.get("gaps", []))
            for row in report["results"]:
                test = row["test"]
                done[job, test] += 1
                statuses = [a["status"] for a in row["attempts"]]
                if not statuses or set(statuses) - set(STATUSES):
                    self.evidence("no result", test)
                    continue
                for attempt in row["attempts"]:
                    self.timing(attempt, test)
                first, last = statuses[0], statuses[-1]
                self.counts["skipped"] += last == "skipped"
                self.counts["first_try_failures"] += first in ("failed", "timeout", "error")
                self.counts["passed_on_retry"] += first != "passed" and last == "passed"
                if last != "passed":
                    self.fault(last, test)
        wanted = {(job, test) for job, spec in jobs.items() for test in spec["tests"]}
        for job, test in done.keys() - wanted:
            self.evidence("unexpected test", test)
        for job, test in wanted - done.keys():
            if test not in self.excepted:
                self.evidence("missing test", test)
        for (job, test), times in done.items():
            if times > 1:
                self.evidence("repeated test", test)
        for job, spec in jobs.items():
            if not spec["tests"] and not spec["may_be_empty"]:
                self.evidence("nothing planned", job)
        self.counts["planned"], self.counts["completed"] = len(wanted), len(wanted & done.keys())

    def breaks(self, faults):
        spec = self.plan["breaks"]
        wanted = set(spec["ids"])
        if not wanted:
            if not spec["may_be_empty"]:
                self.evidence("nothing planned", "breaks")
            if faults is not None and faults["results"]:
                self.evidence("unexpected break", faults["results"][0]["id"])
            return None, None
        if faults is None:
            self.evidence("missing report", "faults.json")
            return None, None
        self.identity(faults, "faults.json")
        done = Counter(row["id"] for row in faults["results"])
        for what in done.keys() - wanted:
            self.evidence("unexpected break", what)
        for what in wanted - done.keys():
            if what not in self.excepted:
                self.evidence("missing break", what)
        for what, times in done.items():
            if times > 1:
                self.evidence("repeated break", what)
        # An excepted break that was not caught is left out of the score that must be reached, not out of the report.
        outcomes, enforced = Counter(), Counter()
        for row in faults["results"]:
            if row["outcome"] not in OUTCOMES:
                self.evidence("no result", row["id"])
            self.timing(row, row["id"])
            outcomes[row["outcome"]] += 1
            if row["outcome"] == "caught" or row["id"] not in self.excepted:
                enforced[row["outcome"]] += 1
            if row["outcome"] == "survived":
                self.counts["survived"] += 1
        for name in ("timeout", "build_error", "invalid"):
            self.counts[f"break_{name}"] = outcomes[name]
        caught, survived, slow = outcomes["caught"], outcomes["survived"], outcomes["timeout"]
        if not caught + survived + slow:
            self.evidence("no usable break", "breaks")
            return None, None
        strict = caught / (caught + survived + slow)
        judged = enforced["caught"] + enforced["survived"] + enforced["timeout"]
        if judged and enforced["caught"] / judged < spec["min_score"]:
            self.failed.append({"kind": "mutation score", "id": "breaks"})
        return (caught + slow) / (caught + survived + slow), strict


def judge(plan, executed, faults=None):
    """The summary of one run. INCOMPLETE when the evidence cannot be trusted, FAIL when it can and shows a fault."""
    try:
        if plan["format"] != FORMAT:
            raise ValueError("unknown format")
        verdict = _Verdict(plan)
        verdict.tests(executed["reports"])
        score, strict = verdict.breaks(faults)
        nothing = not any(s["tests"] for s in plan["jobs"].values()) and not plan["breaks"]["ids"]
        identity = {key: plan[key] for key in IDENTITY}
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return {"verdict": "INCOMPLETE", "problems": [{"kind": "malformed record", "id": repr(error)}]}
    result = ("INCOMPLETE" if verdict.broken else "FAIL" if verdict.failed else "N/A" if nothing else "PASS")
    return {"verdict": result, "problems": verdict.broken + verdict.failed, **identity, **verdict.counts,
            "score": score, "strict_score": strict, "seconds": verdict.seconds}


def check(directory, base=None, head=None):
    """Judge the records in a directory, write summary.json beside them and return the summary."""
    directory = Path(directory)
    records = {}
    try:
        for name in FILES:
            path = directory / f"{name}.json"
            if path.exists():
                records[name] = json.loads(path.read_text())
    except ValueError as error:
        summary = {"verdict": "INCOMPLETE", "problems": [{"kind": "malformed record", "id": repr(error)}]}
    else:
        summary = judge(records.get("plan"), records.get("executed"), records.get("faults"))
    # Evidence ends when the base or the head moves.
    for key, now in (("base", base), ("head", head)):
        if now and summary.get(key) != now:
            summary["verdict"] = "INCOMPLETE"
            summary["problems"].append({"kind": f"old {key}", "id": now})
    (directory / "summary.json").write_text(scrub(json.dumps(summary, indent=2)) + "\n")
    return summary
