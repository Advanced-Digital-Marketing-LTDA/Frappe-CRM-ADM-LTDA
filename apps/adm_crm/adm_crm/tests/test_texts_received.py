import mimetypes
import xml.etree.ElementTree as ElementTree

import frappe
import requests
from bs4 import BeautifulSoup
from frappe.desk.form.assign_to import add as assign
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.phone import to_national
from adm_crm.sms import api
from adm_crm.tests.generators import images, messages, names, sids
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.tests.texts import OUTSIDER, RECORDS, STAFF, STATUSES, people, reloaded, save_text
from adm_crm.tests.web import internet

INBOUND = "adm_crm.sms.api.inbound"
STATUS_CALLBACK = "adm_crm.sms.api.status_callback"
UNSUBSCRIBED = 21610  # Twilio's error for a recipient who replied STOP
media = st.sampled_from(["image/png", "image/gif"]).flatmap(
	lambda kind: st.tuples(st.just(kind), images(kind))
) | st.tuples(st.just("video/mp4"), st.binary(min_size=1, max_size=50))


class TestTextsReceived(SiteCase):
	def text(self, sid: str, people: list[str], body: str = "", **params) -> frappe._dict:
		"""Twilio delivers a text; returns what was saved."""
		sent = {
			"MessageSid": f"SM{sid}",
			"From": people[0],
			"To": people[1],
			"Body": body,
			"NumMedia": "0",
			**params,
		}
		response = self.webhook(INBOUND, sent)
		self.assertEqual(len(ElementTree.fromstring(response.get_data(as_text=True))), 0)
		return frappe.get_doc("SMS Message", {"message_sid": f"SM{sid}"})

	# rule: R-received-1
	@on_site
	@given(RECORDS, people, messages, sids)
	def test_a_text_goes_on_the_lead_or_deal_with_the_number(self, doctype, people, body, sid):
		self.twilio_settings()
		name = self.new_record(doctype, mobile_no=people[0])
		leads = frappe.db.count("CRM Lead")
		saved = self.text(sid, people, body)
		self.assertEqual((saved.reference_doctype, saved.reference_name), (doctype, name))
		self.assertEqual((saved.from_number, saved.to_number, saved.body), (*people, body))
		self.assertEqual((saved.direction, saved.status), ("Incoming", "Received"))
		self.assertEqual(frappe.db.count("CRM Lead"), leads)
		self.assertEqual(reloaded(self), {(doctype, name)})

	# rule: R-received-2
	@on_site
	@given(people, names, names, st.booleans(), sids)
	def test_a_text_of_someone_without_a_lead_makes_one(self, people, first_name, last_name, known, sid):
		self.twilio_settings()
		if known:
			phone = {"phone": people[0], "is_primary_mobile_no": 1}
			frappe.new_doc("Contact", first_name=first_name, last_name=last_name, phone_nos=[phone]).insert()
		saved = self.text(sid, people)
		self.assertEqual(saved.reference_doctype, "CRM Lead")
		lead = frappe.get_doc("CRM Lead", saved.reference_name)
		expected = (first_name, last_name) if known else (to_national(people[0]), None)
		self.assertEqual((lead.first_name, lead.last_name or None), expected)
		self.assertEqual((lead.mobile_no, lead.source), (people[0], "SMS"))
		self.assertEqual(self.text(f"{sid}b", people).reference_name, lead.name)

	# rule: R-received-6
	@on_site
	@given(
		people,
		messages,
		messages,
		sids,
		st.sampled_from(["<script>{}</script>", '<img src="x" onerror="{}">', "<iframe>{}</iframe>"]),
	)
	def test_a_script_in_a_text_is_not_saved(self, people, before, after, sid, script):
		self.twilio_settings()
		body = BeautifulSoup(
			self.text(sid, people, before + script.format("alert(1)") + after).body, "html.parser"
		)
		self.assertEqual(body.find_all(["script", "iframe"]) + body.find_all(onerror=True), [])
		self.assertTrue(body.get_text().startswith(before) and body.get_text().endswith(after))

	# rule: R-received-3
	@on_site
	@given(people, messages, sids, st.integers(2, 4))
	def test_a_text_sent_again_is_saved_once(self, people, body, sid, times):
		self.twilio_settings()
		before = frappe.db.count("SMS Message"), frappe.db.count("CRM Lead")
		for _ in range(times):
			self.text(sid, people, body)
		self.assertEqual(
			(frappe.db.count("SMS Message"), frappe.db.count("CRM Lead")), (before[0] + 1, before[1] + 1)
		)

	# rule: R-received-4
	@on_site
	@given(
		people, st.lists(media, min_size=1, max_size=4), sids, st.text("ABCdef123", min_size=5, max_size=9)
	)
	def test_pictures_of_a_text_are_kept_private_on_it(self, people, pictures, sid, token):
		self.twilio_settings(token=token)
		urls = [f"https://api.twilio.com/media/{sid}/{number}" for number in range(len(pictures))]
		params = {}
		for number, (content_type, _content) in enumerate(pictures):
			params |= {f"MediaUrl{number}": urls[number], f"MediaContentType{number}": content_type}
		saved = self.text(sid, people, NumMedia=str(len(pictures)), **params)
		self.assertEqual(saved.num_media, len(pictures))

		[(method, options)] = [job for job in self.jobs if job[0] == "adm_crm.sms.api.save_media"]
		self.assertTrue(options["enqueue_after_commit"])
		self.events.clear()

		def twilio(request):
			signed_in = requests.auth._basic_auth_str(self.account_sid, token)
			known = request.headers.get("Authorization") == signed_in and request.url in urls
			return (200, pictures[urls.index(request.url)][1]) if known else (401, b"")

		with internet(twilio), self.as_user("Guest"):
			frappe.get_attr(method)(message=options["message"], media=options["media"])
		attached = {"attached_to_doctype": "SMS Message", "attached_to_name": saved.name}
		files = [
			frappe.get_doc("File", name)
			for name in frappe.get_all("File", attached, pluck="name", order_by="file_name")
		]
		self.assertEqual(
			[file.get_content(encodings=[]) for file in files], [content for _, content in pictures]
		)
		self.assertEqual(
			[mimetypes.guess_type(file.file_name)[0] for file in files], [kind for kind, _ in pictures]
		)
		self.assertTrue(all(file.is_private for file in files))
		self.assertEqual(reloaded(self), {(saved.reference_doctype, saved.reference_name)})

	# rule: R-received-4
	@on_site
	@given(people, sids, st.sampled_from([401, 403, 404, 500, 503]))
	def test_a_picture_twilio_does_not_give_is_an_error(self, people, sid, status):
		self.twilio_settings()
		saved = self.text(sid, people)
		with internet(lambda _request: (status, b"no picture")), self.assertRaises(requests.HTTPError):
			api.save_media(saved.name, [("https://api.twilio.com/media", "image/png")])
		self.assertEqual(frappe.db.count("File", {"attached_to_name": saved.name}), 0)

	# rule: R-received-5
	@on_site
	@given(RECORDS, people, messages, sids)
	def test_the_people_assigned_to_the_record_are_told(self, doctype, people, body, sid):
		self.twilio_settings()
		name = self.new_record(doctype, mobile_no=people[0])
		for user in (STAFF, OUTSIDER):
			self.new_user(user, "Sales User")
		assign({"assign_to": [STAFF], "doctype": doctype, "name": name})
		saved = self.text(sid, people, body)
		told = frappe.get_all("CRM Notification", {"notification_type_doc": saved.name}, ["*"])
		self.assertEqual(
			[(n.to_user, n.reference_doctype, n.reference_name) for n in told], [(STAFF, doctype, name)]
		)
		self.assertEqual(BeautifulSoup(told[0].message, "html.parser").get_text(), body)
		about = " ".join(BeautifulSoup(told[0].notification_text, "html.parser").get_text().split())
		self.assertEqual(
			about, f"{to_national(people[0])} texted in {'lead' if doctype == 'CRM Lead' else 'deal'} {name}"
		)
		self.assertIn(
			to_national(people[0]), BeautifulSoup(told[0].notification_text, "html.parser").get_text()
		)


class TestTextStatus(SiteCase):
	# rule: R-status-1
	@on_site
	@given(people, sids, st.lists(st.sampled_from(STATUSES), min_size=1, max_size=3), RECORDS)
	def test_a_sent_text_shows_the_latest_status_twilio_reported(self, people, sid, statuses, doctype):
		self.twilio_settings()
		record = self.new_record(doctype)
		name = save_text(
			doctype,
			record,
			direction="Outgoing",
			status="Queued",
			message_sid=f"SM{sid}",
			to_number=people[0],
		)
		for status in statuses:
			self.webhook(STATUS_CALLBACK, {"MessageSid": f"SM{sid}", "MessageStatus": status})
			self.assertEqual(frappe.db.get_value("SMS Message", name, "status").lower(), status)
		self.assertEqual(reloaded(self), {(doctype, record)})
		self.assertFalse(frappe.db.exists("SMS Opt Out", people[0]))

	# rule: R-status-2
	@on_site
	@given(people, sids, st.just(UNSUBSCRIBED) | st.integers(20001, 63999))
	def test_only_a_recipient_who_unsubscribed_is_marked_as_opted_out(self, people, sid, error):
		self.twilio_settings()
		name = save_text(direction="Outgoing", status="Sent", message_sid=f"SM{sid}", to_number=people[0])
		self.webhook(
			STATUS_CALLBACK,
			{"MessageSid": f"SM{sid}", "MessageStatus": "undelivered", "ErrorCode": str(error)},
		)
		self.assertEqual(frappe.db.get_value("SMS Message", name, "error_code"), str(error))
		self.assertEqual(bool(frappe.db.exists("SMS Opt Out", people[0])), error == UNSUBSCRIBED)

	# rule: R-status-3
	@on_site
	@given(sids, st.sampled_from(STATUSES))
	def test_the_status_of_an_unknown_text_is_refused(self, sid, status):
		self.twilio_settings()
		with self.assertRaises(frappe.DoesNotExistError):
			self.webhook(STATUS_CALLBACK, {"MessageSid": f"SM{sid}", "MessageStatus": status})
