#!/usr/bin/env bash
# run_tests.sh <site number> [run-tests options]: tests adm_crm from the checkout this starts in.
# TEST_LAUNCHER is how Python starts Frappe's command line, if not in the usual way.
set -euo pipefail

export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH=$PWD/apps/adm_crm
bench=$HOME/adm-crm-bench
cd "$bench/sites"
read -ra launcher <<< "${TEST_LAUNCHER:--m frappe.utils.bench_helper}"
exec "$bench/env/bin/python" "${launcher[@]}" frappe --site "test$1.localhost" run-tests --app adm_crm "${@:2}"
