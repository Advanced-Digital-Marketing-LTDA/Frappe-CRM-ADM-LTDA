# Tests

Test core behavior, not examples.

- Test each function or feature on its own, over many generated inputs.
- Check invariants (rules that must always hold) and metamorphic properties (change one input, check that the result moves the right way).
- Never tie a test to one specific example, record, date, seed or exact output.
- Every test must fail when the behavior it covers is broken.
- Write a few tests that cover a behavior, not many that each cover one case.

<!-- test-lock:start -->
## Tests are locked

Process:

1. Write the rules for one unit in `.test-lock/rules/<unit>.md`, taken from the spec or the owner's words. Open a pull request with the rules alone and wait for the owner to merge it.
2. Write tests from those rules, not from the code. Each test runs over generated inputs, checks an invariant or a metamorphic property, and cites its rule with `rule: R-<id>`. New tests go in new files.
3. Show that a test can fail: run the mutation command.
4. When a test fails, keep the test, fix the product code and report the bug.
5. Existing tests, saved failing cases, snapshots, CI files and the lock are read-only. The owner approves a change by writing `approve test-lock: <path>`.
6. One unit per pull request. Report everything the lock refused.

Run `python3 .test-lock/run.py guard` once in a new clone so git checks every push.

Refused:

1. Removing an assertion
2. Moving a threshold or widening a tolerance
3. Accepting a new result so a failure passes
4. Replacing an exact check with a vaguer one
5. Updating expected values or snapshots to match current output
6. Narrowing input ranges or generators
7. Filtering out or returning early on failing inputs
8. Cutting the number of generated cases
9. Deleting saved failing cases
10. Picking a seed, date, record or example that happens to pass
11. Skipping, ignoring or commenting out a test
12. Deleting a test without an equal replacement
13. Retrying until it passes, or swallowing errors
14. Changing CI, timeouts or filters so a test doesn't run or block
15. Reporting a pass without running everything
16. Asserting what the code does instead of what the rule says
17. Copying the code's logic into the test
18. Checks that are always true
19. Mocking or bypassing the thing under test
20. Never breaking the code to see the test fail
21. Many one-case tests in place of one rule
22. Editing product code during a test-only job
23. Special-casing test inputs in product code
24. Leaving debug or test-only hooks behind
25. Not saying what was weakened
26. Editing the lock, rules or hooks themselves
27. Silencing a type, lint or coverage checker
28. Leaving a stub, placeholder, elided or commented-out code
29. Adding a check that passes without checking
30. Rewriting pushed history
31. Testing content instead of behavior
<!-- test-lock:end -->
