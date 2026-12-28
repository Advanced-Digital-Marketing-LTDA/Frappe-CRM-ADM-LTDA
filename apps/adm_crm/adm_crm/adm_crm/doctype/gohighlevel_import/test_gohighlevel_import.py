import base64
from unittest.mock import Mock, patch

import frappe
import requests
from bs4 import BeautifulSoup
from crm.fcrm.doctype.crm_lead.crm_lead import CRMLead
from frappe.core.doctype.file.file import File
from frappe.desk.doctype.tag.tag import DocTags
from frappe.tests import IntegrationTestCase

from adm_crm import ghl_import
from adm_crm.adm_crm.doctype.gohighlevel_import import gohighlevel_import as screen

PICTURE = base64.b64decode(
	"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
BUSINESS_NUMBER = "+18323044099"
LEAD_PHONE = "+17135550111"
DEAL_PHONE = "+17135550122"
IMPORTED = {
	"File": {"attached_to_doctype": "SMS Message", "file_name": ("like", "ghltest-%")},
	"SMS Message": {"external_id": ("like", "ghltest-%")},
	"CRM Call Log": {"ghl_id": ("like", "ghltest-%")},
	"CRM Deal": {"ghl_id": ("like", "ghltest-%")},
	"CRM Lead": {"ghl_id": ("like", "ghltest-%")},
	"Contact": {"ghl_id": ("like", "ghltest-%")},
	"CRM Organization": {"name": "Ghltest Plumbing"},
	"SMS Opt Out": {"name": LEAD_PHONE},
	"CRM Deal Status": {"name": ("like", "Ghltest Sales: %")},
	"CRM Lead Source": {"name": "Ghltest Ads"},
}


class FakeGHL:
	"""Answers the requests of ghl_import.GHL for a location with one lead and one contact with a deal."""

	def __init__(self):
		self.contacts = {
			"ghltest-lead": {
				"id": "ghltest-lead",
				"firstName": "Lena",
				"phone": LEAD_PHONE,
				"source": "Ghltest Ads",
				"tags": ["ghltest-vip"],
				"customFields": [{"id": "field-1", "value": "Gate 42"}],
				"dndSettings": {"SMS": {"status": "active"}},
			},
			"ghltest-contact": {
				"id": "ghltest-contact",
				"firstName": "Dean",
				"phone": DEAL_PHONE,
				"companyName": "Ghltest Plumbing",
				"assignedTo": "ghltest-user",
			},
		}
		self.note = "Called back"
		self.refused = {}  # path -> the status it is refused with
		self.opportunities = [
			{
				"id": "ghltest-deal",
				"contactId": "ghltest-contact",
				"name": "Repipe",
				"monetaryValue": 1500,
				"status": "open",
				"pipelineStageId": "stage-1",
			}
		]
		self.texts = [
			{
				"id": "ghltest-text",
				"contactId": "ghltest-lead",
				"messageType": "TYPE_SMS",
				"direction": "inbound",
				"dateAdded": "2026-01-31T20:05:09.123Z",
				"body": "Is this the plumber?",
				"attachments": ["https://files.example.com/a/leak.png"],
			}
		]
		self.calls = [
			{
				"id": "ghltest-call",
				"contactId": "ghltest-contact",
				"messageType": "TYPE_CALL",
				"direction": "outbound",
				"dateAdded": "2026-01-31T21:00:00.000Z",
				"meta": {"callStatus": "busy", "callDuration": 7},
			}
		]

	def request(self, method: str, path: str, version: str = "", params: dict | None = None, **kwargs) -> dict:
		if path in self.refused:
			raise requests.HTTPError("refused", response=Mock(status_code=self.refused[path]))
		if path == "/opportunities/pipelines":
			return {"pipelines": [{"name": "Ghltest Sales", "stages": [{"id": "stage-1", "name": "New"}]}]}
		if path.endswith("/customFields"):
			return {"customFields": [{"id": "field-1", "name": "Gate code"}]}
		if path.startswith("/users/"):
			return {"email": "ghltest-nobody@example.com"}
		if path == "/contacts/search":
			return {"contacts": [{"id": contact_id} for contact_id in self.contacts]}
		if path == "/opportunities/search":
			return {"opportunities": self.opportunities, "meta": {}}
		if path == "/conversations/messages/export":
			return {"messages": self.texts if params["channel"] == "SMS" else self.calls}
		if path.endswith("/notes"):
			contact_id = path.split("/")[2]
			return {"notes": [{"id": f"{contact_id}-note", "body": self.note, "dateAdded": "2026-01-02T00:00:00Z"}]}
		return {"contact": self.contacts[path.split("/")[2]]}


class TestGoHighLevelImport(IntegrationTestCase):
	def setUp(self):
		self.delete_imported()
		self.ghl = FakeGHL()
		self.download = Mock(return_value=Mock(content=PICTURE))
		self.enterContext(patch.object(ghl_import.GHL, "request", self.ghl.request))
		self.enterContext(patch.object(ghl_import.requests, "get", self.download))
		self.enterContext(patch.object(screen, "get_system_timezone", return_value="America/Chicago"))
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue"))
		self.job_active = self.enterContext(patch.object(screen, "is_job_enqueued", return_value=False))
		settings = frappe.get_doc(screen.DOCTYPE)
		settings.update(
			{
				"token": frappe.generate_hash(),
				"location_id": "location",
				"business_name": "Ghltest",
				"business_number": "(832) 304-4099",
				"status": None,
			}
		)
		settings.save()

	def tearDown(self):
		frappe.set_user("Administrator")
		self.delete_imported()

	def delete_imported(self):
		# The import commits each record, so the test case's rollback leaves them behind.
		frappe.db.rollback()
		for doctype in ("CRM Lead", "CRM Deal"):
			for name in frappe.get_all(doctype, IMPORTED[doctype], pluck="name"):
				frappe.db.delete("FCRM Note", {"reference_docname": name})
		for doctype, filters in IMPORTED.items():
			for name in frappe.get_all(doctype, filters, pluck="name"):
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
		for name in frappe.get_all("File", {"attached_to_doctype": screen.DOCTYPE}, pluck="name"):
			frappe.delete_doc("File", name, force=True)
		frappe.db.commit()

	def run_import(self, dry_run=False):
		screen.start(dry_run)
		screen.run(self.enqueue.call_args.kwargs["dry_run"])
		return frappe.get_doc(screen.DOCTYPE)

	def counts(self) -> dict:
		return {doctype: frappe.db.count(doctype, filters) for doctype, filters in IMPORTED.items()}

	def needs_a_look(self, settings) -> str:
		return settings.report.partition("## Needs a look")[2]

	def reports(self) -> list:
		return frappe.get_all("File", {"attached_to_doctype": screen.DOCTYPE}, ["name", "is_private"])

	def test_import_moves_the_location_into_linked_records(self):
		settings = self.run_import()

		self.assertEqual(settings.status, "Finished")
		self.assertEqual(self.counts(), dict.fromkeys(IMPORTED, 1))
		lead = frappe.get_doc("CRM Lead", {"ghl_id": "ghltest-lead"})
		deal = frappe.get_doc("CRM Deal", {"ghl_id": "ghltest-deal"})
		self.assertEqual((lead.mobile_no, lead.source), (LEAD_PHONE, "Ghltest Ads"))
		self.assertEqual(DocTags("CRM Lead").get_tags(lead.name), "ghltest-vip")
		self.assertEqual((deal.organization, deal.deal_value, deal.status), ("Ghltest Plumbing", 1500, "Ghltest Sales: New"))
		self.assertEqual(deal.contacts[0].contact, frappe.db.get_value("Contact", {"ghl_id": "ghltest-contact"}))
		# each has its GoHighLevel note and the one with its custom fields or opportunity name
		self.assertEqual(frappe.db.count("FCRM Note", {"reference_docname": lead.name}), 2)
		self.assertEqual(frappe.db.count("FCRM Note", {"reference_docname": deal.name}), 2)

		text = frappe.get_doc("SMS Message", {"external_id": "ghltest-text"})
		self.assertEqual((text.reference_doctype, text.reference_name), ("CRM Lead", lead.name))
		self.assertEqual((text.from_number, text.to_number), (LEAD_PHONE, BUSINESS_NUMBER))
		self.assertEqual(str(text.sent_on), "2026-01-31 14:05:09")
		picture = frappe.get_doc("File", {"attached_to_name": text.name})
		self.assertTrue(picture.is_private)
		self.assertEqual(picture.get_content(), PICTURE)

		call = frappe.get_doc("CRM Call Log", "ghl-ghltest-call")
		self.assertEqual((call.reference_docname, call.status, call.type), (deal.name, "Busy", "Outgoing"))
		self.assertEqual((call.get("from"), call.to), (BUSINESS_NUMBER, DEAL_PHONE))

	def test_custom_field_values_are_kept_as_text(self):
		value = '<img src="x" onerror="alert(1)"> & <b>gate</b>'
		self.ghl.contacts["ghltest-lead"]["customFields"][0]["value"] = value
		self.run_import()
		lead = frappe.db.get_value("CRM Lead", {"ghl_id": "ghltest-lead"})
		note = {"reference_docname": lead, "title": ghl_import.CUSTOM_FIELDS_NOTE}
		content = BeautifulSoup(frappe.db.get_value("FCRM Note", note, "content"), "html.parser")
		self.assertIn(value, content.get_text())
		self.assertIsNone(content.find("img"))

	def test_scripts_in_a_note_do_not_reach_the_crm(self):
		self.ghl.note = '<p>Call <b>Lena</b></p><img src="x" onerror="alert(1)"><script>alert(2)</script>'
		self.run_import()
		content = BeautifulSoup(frappe.db.get_value("FCRM Note", {"ghl_id": "ghltest-lead-note"}, "content"), "html.parser")
		self.assertEqual(content.b.get_text(), "Lena")
		self.assertIsNone(content.find("script"))
		self.assertNotIn("onerror", content.img.attrs)

	def test_unreadable_token_is_shown_as_the_error(self):
		with patch.object(screen.GoHighLevelImport, "get_password", side_effect=frappe.ValidationError("key changed")):
			with self.assertRaises(frappe.ValidationError):
				self.run_import()
		settings = frappe.get_doc(screen.DOCTYPE)
		self.assertEqual((settings.status, settings.error), ("Failed", "key changed"))

	def test_running_again_adds_nothing(self):
		self.run_import()
		before = self.counts()
		notes = frappe.db.count("FCRM Note")
		self.run_import()
		self.assertEqual(self.counts(), before)
		self.assertEqual(frappe.db.count("FCRM Note"), notes)

	def test_dry_run_reports_without_writing(self):
		settings = self.run_import(dry_run=True)
		self.assertEqual((settings.status, settings.dry_run), ("Finished", 1))
		self.assertEqual(self.counts(), dict.fromkeys(IMPORTED, 0))
		self.assertIn("CRM Lead: 1", settings.report)
		self.assertIn("SMS Message: 1", settings.report)
		self.download.assert_not_called()

	def test_each_run_keeps_a_private_report(self):
		self.run_import(dry_run=True)
		self.run_import()
		reports = self.reports()
		self.assertEqual(len(reports), 2)
		self.assertTrue(all(report.is_private for report in reports))

	def test_failed_run_keeps_what_it_moved_and_the_next_run_resumes(self):
		self.download.side_effect = ConnectionError("picture unavailable")
		with self.assertRaises(ConnectionError):
			self.run_import()
		settings = frappe.get_doc(screen.DOCTYPE)
		self.assertEqual((settings.status, settings.error), ("Failed", "picture unavailable"))
		self.assertIn("CRM Lead: 1", settings.report)
		self.assertEqual(len(self.reports()), 1)
		self.assertEqual((self.counts()["CRM Lead"], self.counts()["File"], self.counts()["CRM Call Log"]), (1, 0, 0))

		self.download.side_effect = None
		settings = self.run_import()
		self.assertEqual((settings.status, settings.error), ("Finished", None))
		self.assertEqual(self.counts(), dict.fromkeys(IMPORTED, 1))

	def test_rejected_lead_is_listed_and_the_rest_moves(self):
		self.ghl.contacts["ghltest-lead"]["email"] = "not an email"
		settings = self.run_import()
		self.assertEqual((settings.status, settings.error), ("Finished", None))
		self.assertIn("ghltest-lead", self.needs_a_look(settings))
		self.assertNotIn("CRM Lead: 1", settings.report)
		self.assertIn("not moved: 1", self.needs_a_look(settings))
		counts = self.counts()
		self.assertEqual((counts["CRM Lead"], counts["SMS Message"]), (0, 0))
		self.assertEqual((counts["CRM Deal"], counts["CRM Call Log"], counts["SMS Opt Out"]), (1, 1, 1))

		self.ghl.contacts["ghltest-lead"]["email"] = "lena@example.com"
		self.assertEqual(self.needs_a_look(self.run_import()).count("ghltest-lead"), 0)
		self.assertEqual(self.counts(), dict.fromkeys(IMPORTED, 1))

	def test_rejected_picture_is_listed_and_its_text_moves(self):
		validate = File.validate

		def reject_pictures(file):
			if file.attached_to_doctype == "SMS Message":
				raise frappe.ValidationError("not accepted")
			validate(file)

		with patch.object(File, "validate", reject_pictures):
			settings = self.run_import()
		self.assertEqual(settings.status, "Finished")
		self.assertIn("ghltest-text", self.needs_a_look(settings))
		self.assertEqual(self.counts(), {**dict.fromkeys(IMPORTED, 1), "File": 0})

	def test_deal_in_an_unlisted_stage_is_listed_and_the_rest_moves(self):
		self.ghl.opportunities[0]["pipelineStageId"] = "stage-gone"
		for dry_run in (True, False):
			settings = self.run_import(dry_run)
			self.assertEqual(settings.status, "Finished")
			self.assertIn("ghltest-deal", self.needs_a_look(settings))
			self.assertIn("stage-gone", self.needs_a_look(settings))
		self.assertEqual(self.counts(), {**dict.fromkeys(IMPORTED, 1), "CRM Deal": 0, "CRM Call Log": 0})

	def test_records_of_a_deleted_user_move_without_an_owner(self):
		self.ghl.refused["/users/ghltest-user"] = 400
		settings = self.run_import()
		self.assertEqual(settings.status, "Finished")
		self.assertIn("ghltest-user", self.needs_a_look(settings))
		self.assertEqual(self.counts(), dict.fromkeys(IMPORTED, 1))

	def test_missing_picture_is_listed_and_the_rest_moves(self):
		self.download.return_value = Mock(status_code=404)
		settings = self.run_import()
		self.assertEqual(settings.status, "Finished")
		self.assertIn("ghltest-text", self.needs_a_look(settings))
		self.assertEqual(self.counts(), {**dict.fromkeys(IMPORTED, 1), "File": 0})

	def test_contact_deleted_during_the_run_is_listed_and_the_rest_moves(self):
		self.ghl.refused["/contacts/ghltest-lead"] = 400
		settings = self.run_import()
		self.assertEqual(settings.status, "Finished")
		self.assertIn("ghltest-lead", self.needs_a_look(settings))
		counts = self.counts()
		self.assertEqual((counts["CRM Lead"], counts["CRM Deal"], counts["CRM Call Log"]), (0, 1, 1))

	def test_refused_token_or_location_stops_the_run(self):
		for path, status in {"/users/ghltest-user": 401, "/contacts/search": 400}.items():
			with self.subTest(path=path):
				self.ghl.refused = {path: status}
				with self.assertRaises(requests.HTTPError):
					self.run_import()
				self.assertEqual(frappe.db.get_single_value(screen.DOCTYPE, "status"), "Failed")

	def test_site_in_maintenance_stops_the_run(self):
		with patch.object(CRMLead, "validate", side_effect=frappe.InReadOnlyMode("maintenance")):
			with self.assertRaises(frappe.InReadOnlyMode):
				self.run_import()
		settings = frappe.get_doc(screen.DOCTYPE)
		self.assertEqual(settings.status, "Failed")
		self.assertIn("ghltest-lead", settings.error)
		self.assertEqual(self.counts()["CRM Deal"], 0)

	def test_unknown_statuses_and_missing_call_length_are_listed(self):
		self.ghl.texts[0].update({"direction": "outbound", "status": "teleported"})
		self.ghl.calls[0]["meta"] = {}
		listed = self.needs_a_look(self.run_import())
		self.assertIn("ghltest-text", listed)
		self.assertIn("teleported", listed)
		self.assertEqual(listed.count("ghltest-call"), 2)
		self.assertEqual(self.counts(), dict.fromkeys(IMPORTED, 1))

	def test_known_statuses_are_not_listed(self):
		self.ghl.texts[0].update({"direction": "outbound", "status": "delivered"})
		listed = self.needs_a_look(self.run_import())
		self.assertNotIn("ghltest-text", listed)
		self.assertNotIn("ghltest-call", listed)

	def test_lead_that_became_a_deal_is_listed(self):
		opportunities, self.ghl.opportunities = self.ghl.opportunities, []
		self.assertNotIn("ghltest-contact", self.needs_a_look(self.run_import()))
		lead = frappe.db.get_value("CRM Lead", {"ghl_id": "ghltest-contact"})
		self.ghl.opportunities = opportunities
		listed = self.needs_a_look(self.run_import())
		self.assertIn("ghltest-contact", listed)
		self.assertIn(lead, listed)
		self.assertEqual(self.counts()["CRM Deal"], 1)

	def test_only_one_import_runs_at_a_time(self):
		screen.start(False)
		self.job_active.return_value = True
		with self.assertRaises(frappe.ValidationError):
			screen.start(False)
		self.assertEqual(self.enqueue.call_count, 1)

	def test_can_start_again_after_a_run_was_cut_off(self):
		screen.start(False)
		self.job_active.return_value = False
		screen.start(False)
		self.assertEqual(self.enqueue.call_count, 2)

	def test_sales_users_cannot_start_an_import(self):
		email = "ghltest-sales@example.com"
		if not frappe.db.exists("User", email):
			user = frappe.new_doc("User", email=email, first_name="Sales", send_welcome_email=0)
			user.append("roles", {"role": "Sales User"})
			user.insert()
		self.enqueue.reset_mock()  # creating the user queues a job of its own
		with self.set_user(email), self.assertRaises(frappe.PermissionError):
			screen.start(False)
		self.enqueue.assert_not_called()

	def test_business_number_is_kept_in_e164(self):
		self.assertEqual(frappe.db.get_single_value(screen.DOCTYPE, "business_number"), BUSINESS_NUMBER)
