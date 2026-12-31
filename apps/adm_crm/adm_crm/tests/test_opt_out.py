import frappe
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.sms import opt_out
from adm_crm.tests.generators import messages, typed_us_numbers
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.tests.texts import people

# https://www.twilio.com/docs/messaging/tutorials/advanced-opt-out
STOP = ("STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "REVOKE", "OPTOUT")
START = ("START", "UNSTOP", "YES")


def as_typed(words: tuple[str, ...]) -> st.SearchStrategy[str]:
	"""One of the words in any letter case, maybe with spaces around it."""
	spaces = st.sampled_from(["", " ", "\n", "  "])
	cased = st.tuples(st.sampled_from(words), st.lists(st.booleans(), min_size=11, max_size=11)).map(
		lambda typed: "".join(letter.lower() if low else letter for letter, low in zip(*typed, strict=False))
	)
	return st.tuples(spaces, cased, spaces).map("".join)


class TestOptOut(SiteCase):
	# rule: R-optout-1
	@on_site
	@given(people, as_typed(STOP), as_typed(START))
	def test_a_stop_reply_opts_that_number_out_until_a_start_reply(self, people, stop, start):
		opt_out.apply_reply(people[0], stop)
		self.assertEqual([opt_out.is_opted_out(number) for number in people], [True, False])
		saved = frappe.get_doc("SMS Opt Out", people[0])
		self.assertEqual((saved.source, saved.keyword), ("Reply keyword", stop.strip().upper()))
		opt_out.apply_reply(people[1], start)
		self.assertTrue(opt_out.is_opted_out(people[0]))
		opt_out.apply_reply(people[0], start)
		self.assertFalse(opt_out.is_opted_out(people[0]))

	# rule: R-optout-2
	@on_site
	@given(people, st.sampled_from(STOP + START), messages, st.booleans())
	def test_a_keyword_inside_a_message_changes_nothing(self, people, word, message, opted_out):
		if opted_out:
			opt_out.opt_out(people[0], "Manual")
		for body in (f"{word} {message}", f"{message} {word}", None):
			opt_out.apply_reply(people[0], body)
			self.assertEqual(opt_out.is_opted_out(people[0]), opted_out)

	# rule: R-optout-3
	@on_site
	@given(people, st.sampled_from(STOP), st.integers(1, 3))
	def test_opting_out_again_keeps_the_first_record(self, people, word, times):
		opt_out.opt_out(people[0], "Manual")
		for _ in range(times):
			opt_out.apply_reply(people[0], word)
		saved = frappe.get_all("SMS Opt Out", {"phone": people[0]}, pluck="source")
		self.assertEqual(saved, ["Manual"])

	# rule: R-optout-4
	@on_site
	@given(typed_us_numbers)
	def test_an_opt_out_that_staff_type_counts_for_the_number(self, number):
		frappe.new_doc("SMS Opt Out", phone=number[1], source="Manual").insert()
		self.assertTrue(opt_out.is_opted_out(number[0]))
