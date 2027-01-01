"""scripts/ghl_import.py, which imports from outside the site over Frappe's REST API."""

import importlib.util
import json
import os
import sys
import tempfile
from contextlib import chdir, redirect_stderr, redirect_stdout
from html import escape
from io import StringIO
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch
from urllib.parse import unquote

from frappe.tests import IntegrationTestCase
from hypothesis import given, settings
from hypothesis import strategies as st

import adm_crm
from adm_crm.tests.generators import ids
from adm_crm.tests.gohighlevel import CRM, LOCATION, Location, import_into, locations, plain, texts, wild
from adm_crm.tests.web import internet

SCRIPT = Path(adm_crm.__file__).resolve().parents[3] / "scripts" / "ghl_import.py"
spec = importlib.util.spec_from_file_location("ghl_import_script", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

SITE = "crm.example.com"
BUSINESS = "+18325550100"
KEYS = MappingProxyType(
	{
		"GHL_TOKEN": "token",
		"GHL_LOCATION_ID": LOCATION,
		"FRAPPE_URL": f"https://{SITE}/",
		"FRAPPE_API_KEY": "key",
		"FRAPPE_API_SECRET": "secret",
	}
)
# What a record without a series is named by.
NAMED_BY = {
	"SMS Opt Out": "phone",
	"CRM Deal Status": "deal_status",
	"CRM Organization": "organization_name",
	"CRM Lead Source": "source_name",
}
unlimited = settings(deadline=None)


class Site:
	"""Frappe's REST API over a CRM kept in memory."""

	def __init__(self, refusal: tuple[int, dict] | None = None):
		self.crm, self.refusal, self.wrote = CRM(), refusal, 0

	def __call__(self, request):
		if request.headers["Authorization"] != "token key:secret":
			return 401, {}
		doctype = unquote(request.path.rpartition("/")[2])
		if request.method == "GET":
			found = self.crm.find(
				doctype, {field: value for field, _, value in json.loads(request.query["filters"])}
			)
			return 200, {"data": [{"name": found}] if found else []}
		self.wrote += 1
		if self.refusal:
			return self.refusal
		if request.path.startswith("/api/resource/"):
			doc = request.json
			return 200, {"data": {"name": self.crm.insert(doctype, doc, doc.get(NAMED_BY.get(doctype)))}}
		if doctype == "upload_file":
			form, file = request.upload.form, request.upload.files["file"]
			if form["is_private"] == "1":
				self.crm.attach(form["doctype"], form["docname"], file.filename, file.read())
		else:
			self.crm.add_tag(request.json["dt"], request.json["dn"], request.json["tag"])
		return 200, {}


class TestImportScript(IntegrationTestCase):
	def run_script(self, location, site, *options, keys=KEYS, report="report.md") -> tuple[int, str]:
		"""Runs it in an empty folder and returns its exit code and its report."""

		def web(request):
			return site(request) if request.host == SITE else location.answer(request)

		arguments = [
			"ghl_import.py",
			"--business",
			"Test",
			"--business-number",
			BUSINESS,
			"--report",
			report,
			*options,
		]
		with tempfile.TemporaryDirectory() as folder, chdir(folder), internet(web):
			with patch.object(sys, "argv", arguments), patch.dict(os.environ, keys, clear=True):
				with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
					code = script.main()
			written = Path(report)
			return code, written.read_text(encoding="utf-8") if written.exists() else ""

	# rule: R-script-1
	@unlimited
	@given(
		locations(),
		texts("text", "contact-0"),
		st.sampled_from(["America/Chicago", "America/Sao_Paulo", "Asia/Tokyo"]),
	)
	def test_the_script_moves_and_reports_what_the_import_does(self, location, text, timezone):
		location.texts = [text]
		location.files = {url: url.encode() for url in text["attachments"] or []}
		site, crm = Site(), CRM()
		result = self.run_script(location, site, "--timezone", timezone)
		report = import_into(crm, location, timezone=timezone, number=BUSINESS)
		self.assertEqual((site.crm.records, site.crm.tags), (crm.records, crm.tags))
		self.assertEqual(result, (0, report.render(crm.created)))

	# rule: R-script-2
	@unlimited
	@given(locations())
	def test_a_dry_run_counts_the_records_without_writing(self, location):
		site, moved = Site(), Site()
		code, report = self.run_script(location, site, "--dry-run")
		self.run_script(location, moved)
		self.assertEqual((code, site.wrote, site.crm.created.total()), (0, 0, 0))
		counted = {
			doctype: moved.crm.created[doctype]
			for doctype in ("CRM Lead", "Contact", "CRM Deal", "FCRM Note")
		}
		lines = report.splitlines()
		self.assertEqual(
			{doctype for doctype, count in counted.items() if f"- {doctype}: {count}" in lines},
			{d for d, n in counted.items() if n},
		)

	# rule: R-script-3
	@unlimited
	@given(locations(), st.sets(st.sampled_from(sorted(KEYS)), min_size=1), st.booleans())
	def test_without_all_its_keys_the_script_reads_nothing(self, location, missing, empty):
		keys = {
			key: "" if key in missing else value for key, value in KEYS.items() if empty or key not in missing
		}
		site = Site()
		self.assertEqual(self.run_script(location, site, keys=keys), (2, ""))
		self.assertEqual((location.asked, site.wrote), ([], 0))

	# rule: R-script-4
	@unlimited
	@given(st.sampled_from(["../{}.md", "/tmp/{}.md", "a/../../{}.md"]), ids, wild)
	def test_a_report_is_written_only_below_the_current_folder(self, path, name, text):
		with tempfile.TemporaryDirectory() as folder, chdir(folder):
			with self.assertRaises(SystemExit):
				script.write_report(path.format(name), text)
			self.assertFalse(Path(path.format(name)).exists())
			script.write_report(f"{name}.md", text)
			self.assertEqual(Path(f"{name}.md").read_text(encoding="utf-8"), text)

	# rule: R-script-5
	@unlimited
	@given(
		st.sampled_from([409, 417]),
		st.lists(plain.map(str.split).map(" ".join), max_size=3),
		st.sampled_from(["ValidationError", "DuplicateEntryError"]),
	)
	def test_the_report_says_why_the_crm_refused_a_record(self, status, reasons, kind):
		messages = [json.dumps({"message": f"<b>{escape(reason, quote=False)}</b>"}) for reason in reasons]
		site = Site((status, {"exc_type": kind, "_server_messages": json.dumps(messages)}))
		code, report = self.run_script(Location([{"id": "contact"}]), site)
		self.assertEqual(code, 0)
		listed = report.partition("## Needs a look")[2]
		self.assertIn(kind, listed)
		self.assertTrue(all(reason in listed.replace("&amp;", "&") for reason in reasons))
		self.assertNotIn("<b>", listed)

	# rule: R-script-6
	@unlimited
	@given(locations(), st.sampled_from([401, 403, 500, 502, 503]))
	def test_a_site_that_does_not_answer_stops_the_script(self, location, status):
		with self.assertRaisesRegex(RuntimeError, str(status)):
			self.run_script(location, Site((status, {})))
