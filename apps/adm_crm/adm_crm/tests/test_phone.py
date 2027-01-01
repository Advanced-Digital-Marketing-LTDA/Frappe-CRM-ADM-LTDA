import frappe
from hypothesis import given

from adm_crm.phone import to_e164, to_national
from adm_crm.tests.generators import not_numbers, numbers, numbers_abroad, typed_us_numbers, us_numbers
from adm_crm.tests.site import SiteCase, on_site


class TestPhone(SiteCase):
	# rule: R-phone-1
	@on_site
	@given(typed_us_numbers)
	def test_every_way_to_type_a_us_number_gives_its_e164(self, number):
		e164, typed = number
		self.assertEqual(to_e164(typed), e164)

	# rule: R-phone-2
	@on_site
	@given(numbers)
	def test_a_number_shown_to_people_is_still_the_same_number(self, number):
		self.assertEqual(to_e164(number), number)
		self.assertEqual(to_e164(to_national(number)), number)

	# rule: R-phone-3
	@on_site
	@given(us_numbers, numbers_abroad)
	def test_only_numbers_abroad_are_shown_with_their_country_code(self, home, abroad):
		self.assertFalse(to_national(home).startswith("+"))
		self.assertTrue(to_national(abroad).startswith("+"))

	# rule: R-phone-4
	@on_site
	@given(not_numbers)
	def test_what_is_not_a_phone_number_is_refused(self, typed):
		with self.assertRaises(frappe.ValidationError):
			to_e164(typed)
