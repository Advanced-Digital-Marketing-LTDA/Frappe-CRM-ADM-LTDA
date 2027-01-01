from unittest.mock import patch

import frappe
import requests
from crm.fcrm.doctype.crm_lead.crm_lead import CRMLead
from frappe.utils.password import remove_encrypted_password
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.adm_crm.doctype.gohighlevel_import import gohighlevel_import as screen
from adm_crm.ghl_import import Rejected
from adm_crm.tests.generators import ids, images, not_numbers, typed_us_numbers
from adm_crm.tests.gohighlevel import (
	Location,
	contacts,
	plain,
	texts,
)
from adm_crm.tests.screen import ScreenCase, one_location, one_location_twice
from adm_crm.tests.site import on_site


class TestRuns(ScreenCase):
	# rule: R-screen-5
	@on_site
	@given(one_location, ids)
	def test_a_rejected_change_leaves_the_record_as_it_was_and_is_logged(self, location, address):
		location.notes = {}
		self.run_import(location)
		kept, contact = self.imported(), location.contacts[0]
		contact.update({"email": address, "lastName": "New", "tags": []})
		shown = self.run_import(location, update=True)
		records = ("CRM Lead", "Contact")
		self.assertEqual(
			{k: v for k, v in self.imported().items() if k[0] in records},
			{k: v for k, v in kept.items() if k[0] in records},
		)
		listed = [
			line.partition("Not moved: ")[2] for line in shown.report.splitlines() if "Not moved: " in line
		]
		self.assertEqual(frappe.get_all(screen.LOG, {"action": "Error"}, pluck="details"), listed)
		self.assertEqual([address in line for line in listed], [True])
		self.assertEqual(shown.status, "Finished")

	# rule: R-screen-6
	@on_site
	@given(
		one_location,
		st.sampled_from(
			["/contacts/contact-0", "/contacts/contact-0/notes", "/conversations/messages/export", None]
		),
		st.integers(500, 599),
	)
	def test_a_run_that_stops_keeps_what_it_moved_and_the_next_one_resumes(self, location, path, status):
		before = self.written()
		if path:
			location.refused = {path: status}
		else:
			remove_encrypted_password(screen.DOCTYPE, screen.DOCTYPE, "token")
		with self.assertRaises((requests.HTTPError, frappe.ValidationError)) as stopped:
			self.run_import(location)
		frappe.db.rollback()  # as Frappe does with a job that fails
		shown = frappe.get_doc(screen.DOCTYPE)
		self.assertEqual((shown.status, shown.error), ("Failed", str(stopped.exception)))
		self.assertEqual(self.logged("Created"), self.written() - before)
		self.assertEqual(
			[
				shown.error in line
				for line in frappe.get_all(screen.LOG, {"action": "Error"}, pluck="details")
			],
			[True],
		)
		self.assertIn(shown.error, self.reports()[-1].get_content())

		location.refused = {}
		self.settings()
		shown = self.run_import(location)
		self.assertEqual((shown.status, shown.error), ("Finished", None))
		resumed = self.imported()
		self.rollback(save_point="example")
		self.setup_example()
		self.run_import(location)
		self.assertEqual(self.imported(), resumed)

	def reports(self) -> list:
		names = frappe.get_all(
			"File", {"attached_to_doctype": screen.DOCTYPE}, pluck="name", order_by="creation, name"
		)
		return [frappe.get_doc("File", name) for name in names]

	# rule: R-screen-7
	@on_site
	@given(contacts("contact", name=plain))
	def test_a_site_in_maintenance_stops_the_run(self, contact):
		with patch.object(CRMLead, "validate", side_effect=frappe.InReadOnlyMode("maintenance")):
			with self.assertRaises(frappe.InReadOnlyMode):
				self.run_import(Location([contact]))
		shown = frappe.get_doc(screen.DOCTYPE)
		self.assertEqual(shown.status, "Failed")
		self.assertIn("CRM Lead (GoHighLevel ID contact)", shown.error)

	# rule: R-screen-8
	@on_site
	@given(contacts("contact", name=plain), st.lists(st.booleans(), min_size=1, max_size=3))
	def test_each_run_keeps_a_private_report(self, contact, runs):
		before = {file.name for file in self.reports()}
		shown = [self.run_import(Location([contact]), dry_run).report for dry_run in runs]
		new = [file for file in self.reports() if file.name not in before]
		self.assertCountEqual([file.get_content() for file in new], shown)
		event, _, options = self.events[-1]
		self.assertEqual((event, options["doctype"]), ("doc_update", screen.DOCTYPE))
		self.assertTrue(all(file.is_private for file in new))

	# rule: R-screen-9
	@on_site
	@given(st.sampled_from(["", "Queued", "Running", "Finished", "Failed"]), st.booleans(), st.booleans())
	def test_only_one_import_runs_at_a_time(self, status, active, dry_run):
		frappe.db.set_single_value(screen.DOCTYPE, "status", status)
		self.job_active.return_value = active
		shown = frappe.get_doc(screen.DOCTYPE)
		shown.run_method("onload")
		running = active and status in ("Queued", "Running")
		self.assertEqual(shown.get_onload("active"), running)
		if running:
			with self.assertRaises(frappe.ValidationError):
				screen.start(dry_run)
			self.assertEqual(self.jobs, [])
		else:
			screen.start(dry_run)
			self.assertEqual([options["dry_run"] for _, options in self.jobs], [dry_run])
			self.assertEqual(frappe.db.get_single_value(screen.DOCTYPE, "status"), "Queued")

	# rule: R-screen-10
	@on_site
	@given(ids, st.sets(st.sampled_from(["Sales User", "Sales Manager"])), st.booleans())
	def test_only_system_managers_can_start_an_import(self, name, roles, dry_run):
		user = self.new_user(f"{name}@example.com", *roles)
		self.jobs.clear()  # creating the user queues a job of its own
		with self.as_user(user), self.assertRaises(frappe.PermissionError):
			screen.start(dry_run)
		self.assertEqual(self.jobs, [])

	# rule: R-screen-10
	@on_site
	@given(one_location_twice, texts("text", "contact-0", pictures=1), images("image/png"))
	def test_a_system_manager_needs_no_other_role(self, states, text, picture):
		user = self.new_user("import-manager@example.com", "System Manager")
		for update, location in enumerate(states):
			location.texts, location.files = [text], dict.fromkeys(text["attachments"] or [], picture)
			with self.as_user(user):
				shown = self.run_import(location, update=bool(update))
			self.assertEqual((shown.status, shown.error, self.logged("Error")), ("Finished", None, set()))

	# rule: R-screen-11
	@on_site
	@given(typed_us_numbers, ids, not_numbers)
	def test_the_settings_are_kept_clean(self, number, token, wrong):
		self.settings(business_number=number[1], token=f" {token}\n", location_id=f"{token} ")
		saved = frappe.get_doc(screen.DOCTYPE)
		self.assertEqual((saved.business_number, saved.location_id), (number[0], token))
		self.assertEqual(saved.get_password("token"), token)
		with self.assertRaises(frappe.ValidationError):
			self.settings(business_number=wrong)


class TestSiteRecords(ScreenCase):
	# rule: R-screen-12
	@on_site
	@given(plain, ids)
	def test_a_refused_record_leaves_nothing_behind(self, name, address):
		records = screen.SiteRecords(False, "run")
		before = self.written()
		with self.assertRaisesRegex(Rejected, address) as refused:
			records.insert("CRM Lead", {"first_name": name, "email": address})
		self.assertNotIn("<", str(refused.exception))
		self.assertEqual((self.written(), records.created.total(), records.inserting), (before, 0, None))

	# rule: R-screen-13
	@on_site
	@given(
		plain.map(str.strip), st.sets(st.sampled_from(["pool", "vip", "spa"]), min_size=1), st.integers(1, 3)
	)
	def test_a_record_and_a_tag_are_added_and_logged_once(self, name, tags, times):
		records = screen.SiteRecords(False, "run")
		lead = records.insert("CRM Lead", {"first_name": name})
		frappe.db.delete(screen.LOG)
		for _ in range(times):
			records.ensure("CRM Lead Source", f"{name} ads", {"source_name": f"{name} ads"})
			for tag in tags:
				records.add_tag("CRM Lead", lead, tag)
		self.assertEqual(records.created["CRM Lead Source"], 1)
		self.assertEqual(frappe.db.count(screen.LOG, {"record_type": "CRM Lead Source"}), 1)
		self.assertEqual(frappe.db.count(screen.LOG, {"record": lead}), len(tags))

	# rule: R-screen-14
	@on_site
	@given(one_location, st.data())
	def test_a_logged_record_can_be_deleted(self, location, data):
		self.run_import(location)
		note = data.draw(
			st.sampled_from(
				sorted(name for doctype, name in self.logged("Created") if doctype == "FCRM Note")
			)
		)
		frappe.delete_doc("FCRM Note", note)
		self.assertFalse(frappe.db.exists("FCRM Note", note))
