#!/usr/bin/env python3
"""Copies one GoHighLevel location into Frappe CRM.

What moves, and the token's scopes, are described in apps/adm_crm/adm_crm/ghl_import.py, which holds the
import itself. The same import runs from the GoHighLevel Import screen in the CRM.

The script can be run again: what is already in Frappe CRM is skipped. A record Frappe CRM rejects is left out
and listed in the report. It writes a report of what moved and
what did not to the file given with --report.

Usage:
  export GHL_TOKEN=... GHL_LOCATION_ID=...
  export FRAPPE_URL=https://crm.example.com FRAPPE_API_KEY=... FRAPPE_API_SECRET=...
  python3 ghl_import.py --business "Island Time" --business-number +18323044099 \
    --report ghl-import-island-time.md
  add --dry-run to read GoHighLevel and print the counts without writing to Frappe CRM.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "apps" / "adm_crm"))

from adm_crm.ghl_import import GHL, REJECTED_STATUSES, Importer, Rejected, Report  # noqa: E402


class Frappe:
	def __init__(self, url: str, key: str, secret: str, dry_run: bool):
		self.url = url.rstrip("/")
		self.dry_run = dry_run
		self.session = requests.Session()
		self.session.headers.update({"Authorization": f"token {key}:{secret}", "Accept": "application/json"})
		self.created = Counter()

	def call(self, method: str, path: str, **kwargs) -> dict:
		response = self.session.request(method, self.url + path, timeout=60, **kwargs)
		if response.status_code in REJECTED_STATUSES:
			raise Rejected(rejection(response.json()))
		if not response.ok:
			raise RuntimeError(f"{method} {path} failed ({response.status_code}): {response.text[:500]}")
		return response.json()

	def find(self, doctype: str, filters: dict) -> str | None:
		data = self.call(
			"GET",
			f"/api/resource/{doctype}",
			params={"filters": json.dumps([[k, "=", v] for k, v in filters.items()]), "fields": '["name"]', "limit_page_length": 1},
		)["data"]
		return data[0]["name"] if data else None

	def insert(self, doctype: str, doc: dict) -> str:
		name = f"(new {doctype})" if self.dry_run else self.call("POST", f"/api/resource/{doctype}", json=doc)["data"]["name"]
		self.created[doctype] += 1
		return name

	def ensure(self, doctype: str, name: str, doc: dict) -> None:
		if self.dry_run or self.call("GET", f"/api/resource/{doctype}", params={"filters": json.dumps([["name", "=", name]])})["data"]:
			return
		self.insert(doctype, doc)

	def attach(self, doctype: str, name: str, file_name: str, content: bytes) -> None:
		"""Uploads a file and attaches it, private, to the record."""
		if not self.dry_run:
			self.call(
				"POST",
				"/api/method/upload_file",
				files={"file": (file_name, content)},
				data={"doctype": doctype, "docname": name, "is_private": 1},
			)
		self.created["File"] += 1

	def add_tag(self, doctype: str, name: str, tag: str) -> None:
		if self.dry_run:
			return
		self.call("POST", "/api/method/frappe.desk.doctype.tag.tag.add_tag", json={"tag": tag, "dt": doctype, "dn": name})


def rejection(body: dict) -> str:
	"""Why Frappe did not accept a record, from its error response."""
	messages = [json.loads(message)["message"] for message in json.loads(body.get("_server_messages", "[]"))]
	return " ".join(re.sub(r"<[^>]+>", "", ": ".join([body["exc_type"], *messages])).split())


def write_report(path: str, text: str) -> None:
	target = Path(path).resolve()
	if not target.is_relative_to(Path.cwd()):
		raise SystemExit(f"--report must be a file in the current directory or below it, not {path}")
	target.write_text(text, encoding="utf-8")


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--business", required=True, help='Name used in the report, for example "Island Time"')
	parser.add_argument("--report", required=True, help="Markdown file to write the report to, in the current directory or below it")
	parser.add_argument(
		"--business-number",
		required=True,
		help="The location's GoHighLevel phone number, E.164 (+18323044099): the business side of its texts and calls",
	)
	parser.add_argument("--timezone", default="America/Chicago", help="The Frappe site's time zone (System Settings)")
	parser.add_argument("--dry-run", action="store_true", help="Read GoHighLevel, write nothing to Frappe CRM")
	args = parser.parse_args()

	env = {k: os.environ.get(k) for k in ("GHL_TOKEN", "GHL_LOCATION_ID", "FRAPPE_URL", "FRAPPE_API_KEY", "FRAPPE_API_SECRET")}
	missing = [k for k, v in env.items() if not v]
	if missing:
		print("Set " + ", ".join(missing), file=sys.stderr)
		return 2

	ghl = GHL(env["GHL_TOKEN"], env["GHL_LOCATION_ID"])
	frappe = Frappe(env["FRAPPE_URL"], env["FRAPPE_API_KEY"], env["FRAPPE_API_SECRET"], args.dry_run)
	report = Report(args.business)
	Importer(ghl, frappe, report, ZoneInfo(args.timezone), args.business_number).run()
	write_report(args.report, report.render(frappe.created))
	print(f"Done. Report: {args.report}")
	return 0


if __name__ == "__main__":
	sys.exit(main())
