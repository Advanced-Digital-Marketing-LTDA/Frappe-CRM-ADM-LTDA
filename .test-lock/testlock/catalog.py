"""The banned behaviors and what to do instead of each. 1 to 26 are the owner's list; 27 to 30 come from
agent-guard, and 31 is the owner's."""
from dataclasses import dataclass

FIX_CODE = "Keep the test as it is, fix the product code, and report the bug."
ASK = "Stop and ask the owner to approve it, naming the file and the reason."
WRITE_PROPERTY = "Write a property over generated inputs that states an approved rule."

RULES = {
    1: ("Removing an assertion", FIX_CODE),
    2: ("Moving a threshold or widening a tolerance", FIX_CODE),
    3: ("Accepting a new result so a failure passes", FIX_CODE),
    4: ("Replacing an exact check with a vaguer one", FIX_CODE),
    5: ("Updating expected values or snapshots to match current output", FIX_CODE),
    6: ("Narrowing input ranges or generators", FIX_CODE),
    7: ("Filtering out or returning early on failing inputs", "Generate only valid inputs and let every one of them be checked."),
    8: ("Cutting the number of generated cases", "Keep the library's default case count or raise it."),
    9: ("Deleting saved failing cases", FIX_CODE),
    10: ("Picking a seed, date, record or example that happens to pass", WRITE_PROPERTY),
    11: ("Skipping, ignoring or commenting out a test", FIX_CODE),
    12: ("Deleting a test without an equal replacement", ASK),
    13: ("Retrying until it passes, or swallowing errors", "Let the failure surface and fix its cause."),
    14: ("Changing CI, timeouts or filters so a test doesn't run or block", ASK),
    15: ("Reporting a pass without running everything", "Run the full test command on its own, then report its result."),
    16: ("Asserting what the code does instead of what the rule says",
         "Write the rule in .test-lock/rules/, get it merged by the owner, then cite it with 'rule: R-<id>'."),
    17: ("Copying the code's logic into the test", "State the property the result must have instead of recomputing it."),
    18: ("Checks that are always true", "Assert something the mechanic can violate."),
    19: ("Mocking or bypassing the thing under test", "Call the real code; mock only services outside this repository."),
    20: ("Never breaking the code to see the test fail", "Run the mutation command and fix every surviving mutant it requires."),
    21: ("Many one-case tests in place of one rule", WRITE_PROPERTY),
    22: ("Editing product code during a test-only job", "Report the bug and fix it in a separate change."),
    23: ("Special-casing test inputs in product code", "Make the general rule work."),
    24: ("Leaving debug or test-only hooks behind", "Remove the hook."),
    25: ("Not saying what was weakened", "List every refused or approved weakening in the final report."),
    26: ("Editing the lock, rules or hooks themselves", ASK),
    27: ("Silencing a type, lint or coverage checker", "Fix what the checker reports."),
    28: ("Leaving a stub, placeholder, elided or commented-out code", "Write the real code, or report it as not done."),
    29: ("Adding a check that passes without checking", "Implement the check, or leave it failing and say so."),
    30: ("Rewriting pushed history", "Add a new commit."),
    31: ("Testing content instead of behavior", "Test what the product does with its input, or delete the test."),
}

# How a bad test that already exists gets fixed.
FIXES = ("rewrite", "merge", "delete")
# The rules that say something about a test as it stands. The rest judge a change, or what an agent does.
EXISTING = (5, 7, 8, 10, 11, 13, 14, 16, 17, 18, 19, 20, 21, 23, 27, 28, 31)


@dataclass(frozen=True)
class Violation:
    rule: int
    where: str
    detail: str

    def __str__(self):
        title, instead = RULES[self.rule]
        return f"test-lock #{self.rule} ({title}): {self.where}: {self.detail} Instead: {instead}"


def report(violations):
    return "\n".join(sorted({str(v) for v in violations}))
