#!/usr/bin/env bash
# Runs every test and writes JUnit reports to reports/. setup.sh has to have run first.
set -euo pipefail

rm -rf reports
mkdir reports
export reports=$PWD/reports

# One module of Python tests at a time on each of the four sites, the largest first.
test_module() {
	local module=$1
	bash scripts/ci/run_tests.sh $((SLOT + 1)) --module "$module" --junit-xml-output "$reports/$module.xml" \
		> "$reports/$module.log" 2>&1 && grep "^Ran" "$reports/$module.log" && return
	cat "$reports/$module.log"
	return 1
}
export -f test_module
status=0
(cd apps/adm_crm && find adm_crm -name 'test_*.py' -printf '%s %P\n') | sort -rn | sed 's|^[0-9]* |adm_crm.|; s|/|.|g; s|\.py$||' |
	xargs -r -P 4 -I {} --process-slot-var=SLOT bash -c 'set -o pipefail; test_module {}' || status=1
node_modules/.bin/vitest run || status=1
exit $status
