"""Frappe's command line for a run of the tests against a mutant: a failure is what the run is for, so Hypothesis does
not look for a smaller one, and the same mutant always meets the same inputs."""

import runpy

from hypothesis import Phase, settings

settings.register_profile(
	"mutant", phases=(Phase.explicit, Phase.generate), derandomize=True, report_multiple_bugs=False
)
settings.load_profile("mutant")
runpy.run_module("frappe.utils.bench_helper", run_name="__main__", alter_sys=True)
