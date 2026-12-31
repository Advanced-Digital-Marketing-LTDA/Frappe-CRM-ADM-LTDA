from collections import Counter

from hypothesis import given
from hypothesis import strategies as st

from adm_crm.sms.activities import get_activities
from adm_crm.tests.generators import messages, us_numbers
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.tests.texts import RECORDS, save_text


class TestTextsWithoutNumber(SiteCase):
	# rule: R-activity-2
	@on_site
	@given(
		RECORDS,
		st.lists(st.tuples(st.sampled_from([None, ""]) | us_numbers, messages), min_size=1, max_size=4),
	)
	def test_a_text_without_a_number_shows_in_the_activity_tab(self, doctype, texts):
		name = self.new_record(doctype)
		for number, body in texts:
			save_text(doctype, name, from_number=number, body=body)
		shown = [a for a in get_activities(name)[0] if a["activity_type"] == "attachment_log"]
		self.assertEqual(Counter(a["data"]["file_name"] for a in shown), Counter(body for _, body in texts))
		self.assertTrue(all(a["owner"] for a in shown))
