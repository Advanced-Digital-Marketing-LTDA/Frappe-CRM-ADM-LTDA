import frappe
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.adm_crm.doctype.gohighlevel_import import gohighlevel_import as screen
from adm_crm.tests.generators import messages, sids, us_numbers
from adm_crm.tests.screen import ScreenCase
from adm_crm.tests.site import on_site
from adm_crm.tests.texts import RECORDS, STAFF, Twilio, save_text
from adm_crm.tests.web import internet

THREAD = "adm_crm.sms.api.get_thread"
ACTIVITIES = "crm.api.activities.get_activities"
SEND = "adm_crm.sms.api.send"
START = f"{screen.start.__module__}.start"


class TestWebMethods(ScreenCase):
	# rule: R-web-1
	@on_site
	@given(RECORDS, us_numbers, messages)
	def test_staff_can_read_the_texts_of_a_record_and_a_visitor_cannot(self, doctype, number, body):
		name = self.new_record(doctype)
		saved = save_text(doctype, name, from_number=number, body=body)
		staff = self.new_user(STAFF, "Sales Manager")
		record = {"reference_doctype": doctype, "reference_name": name}
		thread = self.request(THREAD, query=record, user=staff)
		self.assertIsInstance(thread, dict)
		self.assertEqual([(text.name, text.body) for text in thread["messages"]], [(saved, body)])
		activities = self.request(ACTIVITIES, query={"name": name}, user=staff)[0]
		self.assertIn(
			(saved, body), [(a.get("name"), a["data"]["file_name"]) for a in activities if a.get("name")]
		)
		for method, query in ((THREAD, record), (ACTIVITIES, {"name": name})):
			with self.assertRaises(frappe.PermissionError):
				self.request(method, query=query)

	# rule: R-web-1
	# rule: R-web-2
	@on_site
	@given(RECORDS, us_numbers, messages, sids, st.sampled_from(["GET", "HEAD"]))
	def test_staff_can_send_a_text_by_post_only_and_a_visitor_cannot(
		self, doctype, number, body, sid, reading
	):
		self.twilio_settings()
		self.phone_settings(sms_enabled=1, sms_number="+18325550100")
		text = {
			"reference_doctype": doctype,
			"reference_name": self.new_record(doctype, mobile_no=number),
			"body": body,
		}
		staff, twilio = self.new_user(STAFF, "Sales Manager"), Twilio(sid)
		with internet(twilio):
			for http, user in ((reading, staff), ("POST", "Guest")):
				with self.assertRaises(frappe.PermissionError):
					self.request(SEND, http, form=text, user=user)
			self.assertEqual(twilio.sent, [])
			self.request(SEND, "POST", form=text, user=staff)
		self.assertEqual([dict(sent)["Body"] for sent in twilio.sent], [body.strip()])

	# rule: R-web-1
	# rule: R-web-2
	@on_site
	@given(st.booleans(), st.sampled_from(["GET", "HEAD"]))
	def test_an_import_is_started_by_post_only_and_not_by_a_visitor(self, dry_run, reading):
		manager = self.new_user(STAFF, "System Manager")
		self.jobs.clear()  # creating the user queues a job of its own
		for http, user in ((reading, manager), ("POST", "Guest")):
			with self.assertRaises(frappe.PermissionError):
				self.request(START, http, form={"dry_run": int(dry_run)}, user=user)
		self.assertEqual(self.jobs, [])
		self.request(START, "POST", form={"dry_run": int(dry_run)}, user=manager)
		self.assertEqual([options["dry_run"] for _, options in self.jobs], [dry_run])
