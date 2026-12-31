import xml.etree.ElementTree as ElementTree
from urllib.parse import urlsplit

import frappe
from frappe.utils import get_datetime, now_datetime
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.tests.generators import sids, us_numbers
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.voice.api import WITHHELD_NUMBER

INCOMING = "adm_crm.voice.api.incoming"
DIAL_STATUS = "adm_crm.voice.api.dial_status"
withheld = st.sampled_from(["anonymous", "Anonymous", "unknown", "Restricted", "unavailable", ""])
# How Twilio says the call to SAS ended, and the call's status in the CRM.
OUTCOMES = [
	("answered", "Completed"),
	("completed", "Completed"),
	("busy", "Busy"),
	("no-answer", "No Answer"),
	("failed", "Failed"),
	("canceled", "Canceled"),
]
# The caller, then a business number and its SAS number for each business.
people = st.lists(us_numbers, min_size=5, max_size=5, unique=True)


class TestIncomingCalls(SiteCase):
	def forward(self, people: list[str], **values) -> list[tuple[str, str]]:
		"""Saves the businesses' forwarding rules and returns them."""
		rules = [(people[1], people[2]), (people[3], people[4])]
		self.phone_settings(
			forwarding_rules=[{"twilio_number": a, "forward_to": b} for a, b in rules], **values
		)
		return rules

	def ring(self, sid: str, caller: str, called: str) -> ElementTree.Element:
		"""What Twilio is told to do with the call."""
		params = {
			"CallSid": f"CA{sid}",
			"From": caller,
			"Caller": caller,
			"To": called,
			"CallStatus": "ringing",
		}
		return ElementTree.fromstring(self.webhook(INCOMING, params).get_data(as_text=True)).find("Dial")

	def call_log(self, sid: str) -> dict:
		return frappe.get_doc("CRM Call Log", f"CA{sid}").as_dict()

	# rule: R-voice-1
	@on_site
	@given(people, st.integers(0, 1), sids, st.integers(5, 600))
	def test_a_call_rings_the_sas_number_of_the_called_business_and_is_logged(
		self, people, business, sid, timeout
	):
		self.twilio_settings()
		called, sas = self.forward(people, dial_timeout=timeout)[business]
		dial = self.ring(sid, people[0], called)
		self.assertEqual((dial.find("Number").text, dial.get("timeout")), (sas, str(timeout)))
		self.assertEqual(urlsplit(dial.get("action")).path, f"/api/method/{DIAL_STATUS}")
		log = self.call_log(sid)
		self.assertEqual((log["from"], log["to"], log["forwarded_to"]), (people[0], called, sas))
		self.assertEqual(
			(log["type"], log["status"], log["telephony_medium"]), ("Incoming", "Ringing", "Twilio")
		)

	# rule: R-voice-2
	@on_site
	@given(people, withheld, sids)
	def test_a_caller_who_hides_their_number_rings_sas_and_is_logged(self, people, caller, sid):
		self.twilio_settings()
		called, sas = self.forward(people)[0]
		self.assertEqual(self.ring(sid, caller, called).find("Number").text, sas)
		self.assertEqual(self.call_log(sid)["from"], WITHHELD_NUMBER)

	# rule: R-voice-3
	@on_site
	@given(people, st.integers(2, 4), sids)
	def test_a_call_sent_again_rings_sas_and_is_logged_once(self, people, times, sid):
		self.twilio_settings()
		called, sas = self.forward(people)[0]
		before = frappe.db.count("CRM Call Log")
		rung = [self.ring(sid, people[0], called).find("Number").text for _ in range(times)]
		self.assertEqual(rung, [sas] * times)
		self.assertEqual(frappe.db.count("CRM Call Log"), before + 1)

	# rule: R-voice-4
	@on_site
	@given(people, st.booleans(), sids)
	def test_calls_are_recorded_only_when_the_crm_records_calls(self, people, record, sid):
		self.twilio_settings(record_calls=record)
		called, _sas = self.forward(people)[0]
		dial = self.ring(sid, people[0], called)
		self.assertEqual(dial.get("record"), "record-from-answer-dual" if record else None)
		self.assertEqual(bool(dial.get("recordingStatusCallback")), record)

	# rule: R-voice-5
	@on_site
	@given(people, sids)
	def test_a_number_without_a_rule_is_refused(self, people, sid):
		self.twilio_settings()
		self.forward(people)
		with self.assertRaises(frappe.ValidationError):
			self.ring(sid, people[2], people[0])

	# rule: R-voice-6
	@on_site
	@given(people, sids, st.sampled_from(OUTCOMES), st.none() | st.integers(0, 7200))
	def test_the_log_shows_how_the_call_to_sas_ended(self, people, sid, outcome, seconds):
		ended, status = outcome
		self.twilio_settings()
		called, _sas = self.forward(people)[0]
		self.ring(sid, people[0], called)
		started = now_datetime()
		length = {} if seconds is None else {"DialCallDuration": str(seconds)}
		response = self.webhook(DIAL_STATUS, {"CallSid": f"CA{sid}", "DialCallStatus": ended, **length})
		self.assertEqual(len(ElementTree.fromstring(response.get_data(as_text=True))), 0)
		log = self.call_log(sid)
		self.assertEqual((log["status"], int(log["duration"] or 0)), (status, seconds or 0))
		self.assertGreaterEqual(get_datetime(log["end_time"]), started.replace(microsecond=0))

	# rule: R-voice-6
	@on_site
	@given(sids, st.sampled_from([outcome for outcome, _ in OUTCOMES]))
	def test_the_end_of_an_unknown_call_is_refused(self, sid, outcome):
		self.twilio_settings()
		with self.assertRaises(frappe.DoesNotExistError):
			self.webhook(DIAL_STATUS, {"CallSid": f"CA{sid}", "DialCallStatus": outcome})
