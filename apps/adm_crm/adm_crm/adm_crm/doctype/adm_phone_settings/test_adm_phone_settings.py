import frappe
from frappe.tests import IntegrationTestCase


class TestADMPhoneSettings(IntegrationTestCase):
	def settings(self, forward_to="713-555-0142", dial_timeout=30):
		settings = frappe.new_doc("ADM Phone Settings")
		settings.dial_timeout = dial_timeout
		settings.append("forwarding_rules", {"twilio_number": "+18323044099", "forward_to": forward_to})
		return settings

	def test_numbers_are_kept_in_e164(self):
		settings = self.settings()
		settings.validate()
		self.assertEqual(settings.forwarding_rules[0].forward_to, "+17135550142")

	def test_number_cannot_forward_to_itself(self):
		with self.assertRaises(frappe.ValidationError):
			self.settings(forward_to="(832) 304-4099").validate()

	def test_ring_time_is_at_least_what_twilio_accepts(self):
		for seconds in (None, 0, 4):
			with self.subTest(seconds=seconds), self.assertRaises(frappe.ValidationError):
				self.settings(dial_timeout=seconds).validate()
		self.settings(dial_timeout=5).validate()
