from unittest.mock import Mock, patch

import frappe
from bs4 import BeautifulSoup
from frappe.tests import IntegrationTestCase

from adm_crm import twilio_account
from adm_crm.voice import api

BUSINESS_NUMBER = "+18323044099"
SAS_NUMBER = "+17135550142"
CALLER = "+17135550111"


class TestIncomingCalls(IntegrationTestCase):
	def setUp(self):
		settings = frappe.new_doc("ADM Phone Settings")
		settings.dial_timeout = 30
		settings.append("forwarding_rules", {"twilio_number": BUSINESS_NUMBER, "forward_to": SAS_NUMBER})
		self.enterContext(patch.object(api.frappe, "get_cached_doc", return_value=settings))
		self.enterContext(patch.object(api.Twilio, "connect", return_value=Mock(settings=Mock(record_calls=0))))
		self.enterContext(patch.object(twilio_account, "validate_webhook", side_effect=lambda: self.args))
		self.call_sid = f"CA{frappe.generate_hash(length=32)}"
		self.addCleanup(self.delete_call_log)

	def delete_call_log(self):
		# Frappe CRM commits the call log, so the test's rollback does not remove it.
		frappe.delete_doc("CRM Call Log", self.call_sid, force=True, ignore_missing=True)
		frappe.db.commit()

	def ring(self, caller: str) -> str:
		"""The number Twilio is told to dial."""
		self.args = frappe._dict(
			CallSid=self.call_sid, From=caller, Caller=caller, To=BUSINESS_NUMBER, CallStatus="ringing"
		)
		return BeautifulSoup(api.incoming().get_data(as_text=True), "html.parser").find("number").text

	def call_log(self) -> dict:
		return frappe.db.get_value("CRM Call Log", self.call_sid, ["from", "forwarded_to", "status"], as_dict=True)

	def test_call_rings_sas_and_is_logged(self):
		self.assertEqual(self.ring(CALLER), SAS_NUMBER)
		self.assertEqual(self.call_log(), {"from": CALLER, "forwarded_to": SAS_NUMBER, "status": "Ringing"})

	def test_caller_without_a_number_rings_sas_and_is_logged(self):
		for caller in ("anonymous", "Anonymous", "unknown", "Restricted", ""):
			with self.subTest(caller=caller):
				self.assertEqual(self.ring(caller), SAS_NUMBER)
				self.assertEqual(self.call_log()["from"], api.WITHHELD_NUMBER)
				self.delete_call_log()

	def test_same_call_sent_twice_rings_sas_and_is_logged_once(self):
		self.ring(CALLER)
		self.assertEqual(self.ring(CALLER), SAS_NUMBER)
		self.assertEqual(frappe.db.count("CRM Call Log", {"id": self.call_sid}), 1)
