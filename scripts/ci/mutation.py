"""Mutates the product code changed since $TEST_LOCK_BASE and fails when the tests catch too few of the mutants.

Cosmic Ray mutates the Python and Stryker the JavaScript. A Python mutant runs in a copy of the checkout with a test
site of its own, several at a time, against the test modules that run its line, the fastest first. A change with more
than SAMPLE Python mutants is judged by a sample, which is always the same for the same code. The share to catch is
min_score in the base branch's .test-lock/config.json. In a GitHub job the mutants and their outcomes are left in
$TEST_LOCK_EVIDENCE, in the form test-lock's PROOF.md describes.
"""

import ast
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from queue import Queue

from cosmic_ray.ast import ast_nodes, get_ast
from cosmic_ray.mutating import mutate_code
from cosmic_ray.plugins import get_operator, operator_names

SITES = 4  # as many as scripts/ci/setup.sh makes
SAMPLE = 200
APP = Path("apps/adm_crm")
PRODUCT = (f"{APP}/adm_crm/", "scripts/ghl_import.py")
TESTS = f"{APP}/adm_crm/tests/"
# In this code `|` only joins types in annotations, which no test can see, and `**` only unpacks, so that breaking it
# leaves no code that runs.
UNUSED = ("core/ReplaceBinaryOperator_BitOr_", "core/ReplaceBinaryOperator_Pow_")
# What Stryker calls the outcomes of the proof format.
OUTCOMES = {
	"Killed": "caught",
	"Survived": "survived",
	"NoCoverage": "survived",
	"Timeout": "timeout",
	"CompileError": "build_error",
	"RuntimeError": "build_error",
}


@dataclass(frozen=True)
class Mutant:
	path: str
	operator: str
	occurrence: int
	line: int
	column: int

	@property
	def id(self) -> str:
		return f"{self.path}:{self.line}:{self.column}:{self.operator}:{self.occurrence}"


@dataclass
class Module:
	"""A module of tests: how long it takes and the product lines it runs."""

	name: str
	seconds: float = 0
	lines: dict[str, set[int]] = field(default_factory=dict)


def now() -> str:
	return datetime.now(UTC).isoformat()


def git(*args: str) -> str:
	return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def changed_lines(since: str) -> dict[str, set[int]]:
	"""{path: its new or changed lines} for the product code."""
	lines, path = {}, None
	for line in git("diff", "--no-ext-diff", "--no-renames", "-U0", since, "--", *PRODUCT).splitlines():
		if line.startswith("+++ "):
			path = line.removeprefix("+++ ").removeprefix("b/")
		elif hunk := re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line):
			start, count = int(hunk[1]), int(hunk[2] or 1)
			lines.setdefault(path, set()).update(range(start, start + count))
	return {p: found for p, found in lines.items() if found and not p.startswith(TESTS)}


def mutants(path: str, lines: set[int]):
	nodes = list(ast_nodes(get_ast(Path(path).read_text())))
	for name in operator_names():
		operator = get_operator(name)
		if operator.arguments() or name.startswith(UNUSED):
			continue
		places = (place for node in nodes for place in operator().mutation_positions(node))
		for occurrence, ((first, column), (last, _)) in enumerate(places):
			if lines & set(range(first, last + 1)):
				yield Mutant(path, name, occurrence, first, column)


def statement_lines(path: str, line: int) -> set[int]:
	"""The lines of the innermost statement around a line, without the statements inside it."""
	inside = []
	for node in ast.walk(ast.parse(Path(path).read_text())):
		if isinstance(node, (ast.stmt, ast.ExceptHandler)):
			# A function's decorators come before the line that it starts on.
			first = min(
				[node.lineno, *(decorator.lineno for decorator in getattr(node, "decorator_list", []))]
			)
			if first <= line <= node.end_lineno:
				body = getattr(node, "body", None)
				inside.append(range(first, body[0].lineno if body else node.end_lineno + 1))
	return set(min((lines for lines in inside if line in lines), key=len))


class Copy:
	"""A copy of the checkout, tested on its own site."""

	def __init__(self, folder: Path, site: int):
		self.folder, self.site, self.output = folder, site, ""
		shutil.copytree(
			".", folder, symlinks=True, ignore=shutil.ignore_patterns(".git", "node_modules", "reports")
		)

	def test(self, module: Module, launcher: str, limit: float | None = None) -> str:
		"""What a module of tests makes of the copy, in the words of the proof format."""
		with tempfile.TemporaryFile("w+", errors="replace") as log:
			process = subprocess.Popen(
				["bash", "scripts/ci/run_tests.sh", str(self.site), "--module", module.name, "--failfast"],
				cwd=self.folder,
				env={**os.environ, "TEST_LAUNCHER": launcher},
				stdin=subprocess.DEVNULL,
				stdout=log,
				stderr=subprocess.STDOUT,
				start_new_session=True,
			)
			try:
				code = process.wait(limit)
			except subprocess.TimeoutExpired:
				os.killpg(process.pid, signal.SIGKILL)
				process.wait()
				return "timeout"
			log.seek(0)
			self.output = log.read()
		if code == 0:
			return "survived"
		return "caught" if re.search(r"^FAILED \(", self.output, re.M) else "build_error"

	def test_unchanged(self, module: Module) -> None:
		if self.test(module, str(self.folder / "scripts/ci/launch_mutant.py")) != "survived":
			sys.exit(f"{module.name} fails on site {self.site} without a mutant:\n{self.output[-4000:]}")

	def measure(self, module: Module) -> None:
		"""Notes how long the module takes and which lines of the product code it runs."""
		started = time.monotonic()
		self.test_unchanged(module)
		module.seconds = time.monotonic() - started
		data, report = self.folder / f"{module.name}.coverage", self.folder / f"{module.name}.json"
		coverage = f"-m coverage run --data-file={data} --include={self.folder}/*"
		if self.test(module, f"{coverage} -m frappe.utils.bench_helper") != "survived":
			sys.exit(f"{module.name} fails on site {self.site} without a mutant:\n{self.output[-4000:]}")
		python = Path.home() / "adm-crm-bench/env/bin/python"
		show = ["-m", "coverage", "json", "-q", f"--data-file={data}", "-o", report]
		subprocess.run([python, *show], cwd=self.folder, check=True)
		files = json.loads(report.read_text())["files"]
		module.lines = {path: set(found["executed_lines"]) for path, found in files.items()}

	def judge(self, mutant: Mutant, modules: list[Module]) -> dict:
		file = self.folder / mutant.path
		original, started, outcome = file.read_text(), now(), "survived"
		lines = statement_lines(mutant.path, mutant.line)
		file.write_text(mutate_code(original, get_operator(mutant.operator)(), mutant.occurrence))
		try:
			for module in modules:
				if outcome == "survived" and lines & module.lines.get(mutant.path, set()):
					launcher = str(self.folder / "scripts/ci/launch_mutant.py")
					outcome = self.test(module, launcher, limit=5 * module.seconds + 30)
		finally:
			file.write_text(original)
		print(f"{outcome}: {mutant.id}", flush=True)
		return {"id": mutant.id, "outcome": outcome, "started": started, "ended": now()}


def judge_python(chosen: list[Mutant]) -> list[dict]:
	files = sorted(Path(TESTS).glob("test_*.py"), key=lambda file: -file.stat().st_size)
	modules = [Module(".".join(file.relative_to(APP).with_suffix("").parts)) for file in files]
	with tempfile.TemporaryDirectory() as box, ThreadPoolExecutor(SITES) as pool:
		free = Queue()
		for site in range(1, SITES + 1):
			free.put(Copy(Path(box, str(site)).resolve(), site))

		def on_a_copy(work, *args):
			copy = free.get()
			try:
				return work(copy, *args)
			finally:
				free.put(copy)

		list(pool.map(lambda module: on_a_copy(Copy.measure, module), modules))
		modules.sort(key=lambda module: module.seconds)
		results = list(pool.map(lambda mutant: on_a_copy(Copy.judge, mutant, modules), chosen))
		# A mutant that left something behind on a site could have failed the tests of the next one.
		list(pool.map(lambda module: on_a_copy(Copy.test_unchanged, module), modules))
	return results


def judge_javascript(changed: dict[str, set[int]]) -> list[dict]:
	places = ",".join(
		f"{path}:{line}-{line}" for path, lines in sorted(changed.items()) for line in sorted(lines)
	)
	started = now()
	report = Path("reports/mutation.json")
	report.unlink(missing_ok=True)
	subprocess.run(["node_modules/.bin/stryker", "run", "--mutate", places], check=True)
	return [
		{
			"id": f"{path}:{m['location']['start']['line']}:{m['location']['start']['column']}:{m['mutatorName']}:{m['id']}",
			"outcome": OUTCOMES[m["status"]],
			"started": started,
			"ended": now(),
		}
		for path, file in json.loads(report.read_text())["files"].items()
		for m in file["mutants"]
		if m["status"] != "Ignored"
	]


def main() -> int:
	base = os.environ["TEST_LOCK_BASE"]
	goal = json.loads(git("show", f"{base}:.test-lock/config.json"))["min_score"]
	changed = changed_lines(git("merge-base", base, "HEAD").strip())
	scripts = {path: lines for path, lines in changed.items() if path.endswith(".js")}
	found = [
		m for path, lines in sorted(changed.items()) if path.endswith(".py") for m in mutants(path, lines)
	]
	chosen = random.Random("\n".join(m.id for m in found)).sample(found, min(SAMPLE, len(found)))
	print(f"{len(found)} Python mutants, {len(chosen)} to run.", flush=True)
	results = (judge_python(chosen) if chosen else []) + (judge_javascript(scripts) if scripts else [])
	if "TEST_LOCK_EVIDENCE" in os.environ:
		folder = Path(os.environ["TEST_LOCK_EVIDENCE"])
		(folder / "breaks.json").write_text(json.dumps({"ids": [r["id"] for r in results]}))
		(folder / "faults.json").write_text(json.dumps({"results": results}))
	judged = [r for r in results if r["outcome"] != "build_error"]
	caught = sum(r["outcome"] == "caught" for r in judged)
	print(f"{caught} of {len(judged)} mutants that ran were caught. Goal: {goal:.0%}.")
	if results and not judged:
		print("No mutant left code that runs.")
		return 1
	return 0 if caught >= goal * len(judged) else 1


if __name__ == "__main__":
	sys.exit(main())
