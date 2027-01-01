"""What the tests of the GoHighLevel Import screen share: an import inside the site, with the site's own records."""

from datetime import timedelta
from unittest.mock import patch

import frappe
from hypothesis import strategies as st

from adm_crm.adm_crm.doctype.gohighlevel_import import gohighlevel_import as screen
from adm_crm.tests.gohighlevel import (
	OWNER_EMAIL,
	Location,
	locations_of_shape,
	plain,
)
from adm_crm.tests.site import SiteCase
from adm_crm.tests.web import internet

BUSINESS = "+18325550100"
# The fields that an import fills, besides the tables of contacts, emails and phone numbers.
FIELDS = {
	"CRM Lead": [
		"first_name",
		"last_name",
		"email",
		"mobile_no",
		"organization",
		"website",
		"source",
		"lead_owner",
	],
	"Contact": ["first_name", "last_name", "company_name", "email_id", "mobile_no", "phone"],
	"CRM Deal": ["organization", "deal_value", "status", "lost_reason", "lost_notes", "deal_owner", "source"],
	"FCRM Note": ["title", "content"],
}
WRITTEN = (
	*FIELDS,
	"SMS Message",
	"CRM Call Log",
	"File",
	"SMS Opt Out",
	"CRM Organization",
	"CRM Lead Source",
	"CRM Deal Status",
)
# A person alone or with a deal, which is a lead or a contact with a deal in the CRM.
one_person = st.lists(st.integers(0, 1), min_size=1, max_size=1)
one_location = one_person.flatmap(lambda shape: locations_of_shape(shape, name=plain))
one_location_twice = one_person.flatmap(
	lambda shape: st.tuples(locations_of_shape(shape, name=plain), locations_of_shape(shape, name=plain))
)


class ScreenCase(SiteCase):
	def setUp(self):
		super().setUp()
		self.job_active = self.enterContext(patch.object(screen, "is_job_enqueued", return_value=False))
		if not frappe.db.exists("User", OWNER_EMAIL):
			self.new_user(OWNER_EMAIL)
			self.addCleanup(frappe.delete_doc, "User", OWNER_EMAIL, force=True)

	def setup_example(self):
		super().setup_example()
		self.job_active.return_value = False
		self.settings(update_existing=0, status=None)
		frappe.db.commit()

	def settings(self, **values):
		doc = frappe.get_doc(screen.DOCTYPE)
		filled = {
			"token": "token",
			"location_id": "location",
			"business_name": "Test",
			"business_number": BUSINESS,
		}
		return doc.update({**filled, **values}).save()

	def run_import(self, location: Location, dry_run: bool = False, update: bool = False):
		"""Starts an import on the screen, does its background job and returns the screen."""
		frappe.db.set_single_value(screen.DOCTYPE, "update_existing", int(update))
		frappe.db.delete(screen.LOG)
		self.jobs.clear()
		with internet(location.answer):
			screen.start(dry_run)
			[(job, options)] = self.jobs
			self.assertTrue(options["enqueue_after_commit"])
			# GoHighLevel is read one contact at a time, so a large location takes hours.
			self.assertGreaterEqual(options["timeout"], timedelta(days=1).total_seconds())
			job(dry_run=options["dry_run"])
		return frappe.get_doc(screen.DOCTYPE)

	def written(self) -> set[tuple[str, str]]:
		"""The names of the records an import can write, without the runs' reports."""
		filters = {"File": {"attached_to_doctype": ("!=", screen.DOCTYPE)}}
		return {
			(doctype, name)
			for doctype in WRITTEN
			for name in frappe.get_all(doctype, filters.get(doctype), pluck="name")
		}

	def logged(self, action: str) -> set[tuple[str, str]]:
		lines = frappe.get_all(screen.LOG, {"action": action}, ["record_type", "record"])
		return {(line.record_type, line.record) for line in lines}

	def imported(self) -> dict:
		"""What the imported records hold, by what identifies them in GoHighLevel, without spaces around a value."""
		found = {}
		for doctype, fields in FIELDS.items():
			for name in frappe.get_all(doctype, pluck="name"):
				doc = frappe.get_doc(doctype, name)
				on = doctype == "FCRM Note" and frappe.db.get_value(
					doc.reference_doctype, doc.reference_docname, "ghl_id"
				)
				if doc.ghl_id or on:
					found[doctype, doc.ghl_id or on] = [
						str(doc.get(field) or "").strip() for field in fields
					] + self.tables(doc)
		return found

	def tables(self, doc) -> list:
		return [
			[
				(row.phone, row.is_primary_mobile_no, row.is_primary_phone)
				for row in doc.get("phone_nos") or []
			],
			[(row.email_id, row.is_primary) for row in doc.get("email_ids") or []],
			[
				(row.contact and frappe.db.get_value("Contact", row.contact, "ghl_id"), row.is_primary)
				for row in doc.get("contacts") or []
			],
		]
