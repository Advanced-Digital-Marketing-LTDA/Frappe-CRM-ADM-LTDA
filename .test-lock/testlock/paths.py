"""What kind of file a repository path is."""
import re
from fnmatch import fnmatch

LOCK = ("/.test-lock/", "/.githooks/", "/.claude/settings.json", "/.claude/settings.local.json", "/.github/CODEOWNERS")
JUDGE_NAMES = (
    "pytest.ini", "tox.ini", "conftest.py", "jest.config.*", "jest.setup.*", "vitest.config.*", "vitest.setup.*",
    "playwright.config.*", "cypress.config.*", ".mocharc*", "karma.conf.*", "mutants.toml", "nextest.toml",
    "stryker.conf*", "codecov.yml", ".coveragerc", ".gitlab-ci.yml", "azure-pipelines.yml", "Jenkinsfile",
    "eslint.config.*", ".eslintrc*", "tsconfig*.json", "biome.json", "biome.jsonc", "ruff.toml", ".ruff.toml", "mypy.ini",
    ".flake8", "pylintrc", ".pylintrc", "clippy.toml", ".clippy.toml", ".golangci.y*ml", ".pre-commit-config.yaml",
    "lefthook.yml", "Makefile", "makefile", "GNUmakefile", "*.mk", "justfile", "Taskfile.yml",
)
JUDGE_DIRS = ("/.github/", "/.cargo/", "/.circleci/", "/.husky/")
CASE_DIRS = ("/proptest-regressions/", "/.hypothesis/", "/testdata/fuzz/", "/fuzz/corpus/")
SNAPSHOT_DIRS = ("/__snapshots__/", "/snapshots/", "/golden/")
SNAPSHOT_NAMES = ("*.snap", "*.snap.new", "*.ambr", "*.golden", "*.approved.*")
TEST_DIRS = ("/tests/", "/test/", "/__tests__/", "/spec/", "/specs/", "/e2e/", "/testing/")
TEST_NAMES = re.compile(
    r"^(test_.*\.py|.*_test\.(py|go|rs|cc|cpp)|tests?\.(rs|py)|.*\.(test|spec)\.[cm]?[jt]sx?|"
    r".*(Test|Tests)\.(java|kt|cs|swift)|.*_spec\.rb)$"
)

# A script named after a test, in a scripts folder outside the product code. Its text says whether it checks anything.
CHECK_SCRIPT = re.compile(r"^(?!(?:.*/)?src/)(?:.*/)?scripts/(?:.*/)?test-[^/]*$")


def category(path, judge_globs=()):
    """One of: lock, rules, case, snapshot, judge, test, source."""
    rooted = "/" + path
    name = path.rsplit("/", 1)[-1]
    if rooted.startswith("/.test-lock/rules/") and name.endswith(".md"):
        return "rules"
    if any(rooted.startswith(p) if p.endswith("/") else rooted == p for p in LOCK):
        return "lock"
    if name.endswith(".proptest-regressions") or any(d in rooted for d in CASE_DIRS):
        return "case"
    if any(d in rooted for d in SNAPSHOT_DIRS) or any(fnmatch(name, g) for g in SNAPSHOT_NAMES):
        return "snapshot"
    if (any(rooted.startswith(d) for d in JUDGE_DIRS) or any(fnmatch(name, g) for g in JUDGE_NAMES)
            or any(fnmatch(path, g) for g in judge_globs)):
        return "judge"
    if TEST_NAMES.match(name) or any(d in rooted for d in TEST_DIRS):
        return "test"
    return "source"
