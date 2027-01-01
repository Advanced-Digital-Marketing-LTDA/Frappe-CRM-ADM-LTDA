import frappe
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.tests.generators import not_numbers, sids, two_numbers, typed_us_numbers, us_numbers
from adm_crm.tests.site import PHONE_SETTINGS, SiteCase, on_site

SHORTEST_RING = 5  # seconds, what Twilio accepts


class TestPhoneSettings(SiteCase):
	def refused(self, **values):
		with self.assertRaises(frappe.ValidationError):
			self.phone_settings(**values)

	# rule: R-settings-1
	@on_site
	@given(st.lists(typed_us_numbers, min_size=3, max_size=3, unique_by=lambda number: number[0]))
	def test_numbers_are_kept_in_e164(self, typed):
		sms, business, sas = typed
		self.phone_settings(
			sms_number=sms[1], forwarding_rules=[{"twilio_number": business[1], "forward_to": sas[1]}]
		)
		saved = frappe.get_doc(PHONE_SETTINGS)
		rule = saved.forwarding_rules[0]
		self.assertEqual(
			(saved.sms_number, rule.twilio_number, rule.forward_to), (sms[0], business[0], sas[0])
		)

	# rule: R-settings-1
	@on_site
	@given(not_numbers, us_numbers)
	def test_what_is_not_a_phone_number_is_refused(self, wrong, number):
		self.refused(forwarding_rules=[{"twilio_number": wrong, "forward_to": number}])
		self.refused(forwarding_rules=[{"twilio_number": number, "forward_to": wrong}])
		self.refused(sms_number=wrong)

	# rule: R-settings-2
	@on_site
	@given(typed_us_numbers)
	def test_a_number_cannot_forward_to_itself(self, number):
		self.refused(forwarding_rules=[{"twilio_number": number[0], "forward_to": number[1]}])

	# rule: R-settings-3
	@on_site
	@given(typed_us_numbers, two_numbers(us_numbers))
	def test_a_number_has_one_forwarding_rule(self, number, targets):
		spellings = zip(number, targets, strict=True)
		self.refused(
			forwarding_rules=[{"twilio_number": typed, "forward_to": target} for typed, target in spellings]
		)

	# rule: R-settings-4
	@on_site
	@given(st.integers(0, 600))
	def test_ring_time_is_at_least_what_twilio_accepts(self, seconds):
		if seconds < SHORTEST_RING:
			self.refused(dial_timeout=seconds)
		else:
			self.phone_settings(dial_timeout=seconds)
			self.assertEqual(frappe.get_doc(PHONE_SETTINGS).dial_timeout, seconds)

	# rule: R-settings-5
	@on_site
	@given(sids, st.integers(0, 33), st.sampled_from("gZ -"))
	def test_only_a_messaging_service_sid_is_accepted(self, sid, position, wrong):
		service = f"MG{sid}"
		self.phone_settings(messaging_service_sid=f" {service} ")
		self.assertEqual(frappe.get_doc(PHONE_SETTINGS).messaging_service_sid, service)
		self.refused(messaging_service_sid=service[:position] + wrong + service[position + 1 :])
		self.refused(messaging_service_sid=service + sid[0])
		self.refused(messaging_service_sid=service[:-1])
