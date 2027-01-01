from datetime import datetime

import frappe
from crm.fcrm.doctype.crm_lead.crm_lead import convert_to_deal
from frappe.utils import get_datetime
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.sms import api, opt_out
from adm_crm.sms.activities import get_activities
from adm_crm.tests.generators import images, messages, names, numbers, us_numbers
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.tests.texts import OUTSIDER, RECORDS, reloaded, save_text

times = st.datetimes(datetime(2020, 1, 1), datetime(2026, 1, 1)).map(
	lambda moment: moment.replace(microsecond=0)
)
texts = st.lists(
	st.tuples(times, st.sampled_from(["Incoming", "Outgoing"]), st.just("") | messages), max_size=5
)


class TestThreads(SiteCase):
	def save_texts(
		self, doctype: str, name: str, texts: list[tuple], number: str = "+17135550111"
	) -> list[str]:
		"""Saves the texts on the record and returns their names."""
		saved = []
		for sent_on, direction, body in texts:
			who = {"sent_by": "Administrator"} if direction == "Outgoing" else {"from_number": number}
			saved.append(save_text(doctype, name, sent_on=sent_on, direction=direction, body=body, **who))
		return saved

	def assert_thread(self, doctype: str, name: str, texts: list[str]) -> None:
		"""The thread shows exactly these texts, oldest first."""
		thread = api.get_thread(doctype, name)
		self.assertIsInstance(thread, dict)
		shown = thread["messages"]
		self.assertCountEqual([message.name for message in shown], texts)
		moments = [message.sent_on for message in shown]
		self.assertEqual(moments, sorted(moments))

	# rule: R-thread-1
	@on_site
	@given(RECORDS, texts, texts)
	def test_a_record_shows_its_own_texts_oldest_first(self, doctype, texts, others):
		name, other = self.new_record(doctype), self.new_record(doctype)
		saved = self.save_texts(doctype, name, texts)
		self.save_texts(doctype, other, others)
		self.assert_thread(doctype, name, saved)

	# rule: R-thread-2
	@on_site
	@given(texts, texts, us_numbers)
	def test_a_deal_also_shows_the_texts_of_its_lead(self, before, after, number):
		lead = self.new_lead(mobile_no=number, email="a@example.com")
		on_lead = self.save_texts("CRM Lead", lead, before)
		deal = convert_to_deal(lead)
		on_deal = self.save_texts("CRM Deal", deal, after)
		self.assert_thread("CRM Deal", deal, on_lead + on_deal)
		self.assert_thread("CRM Lead", lead, on_lead)
		# In the deal's activities, CRM marks what came from its lead.
		for name, marked in ((deal, set(on_lead)), (lead, set())):
			self.assertEqual(
				{
					a.get("name")
					for a in get_activities(name)[0]
					if a["activity_type"] == "attachment_log" and a["is_lead"]
				},
				marked,
			)
		api.publish(frappe._dict(reference_doctype="CRM Lead", reference_name=lead))
		self.assertEqual(reloaded(self), {("CRM Lead", lead), ("CRM Deal", deal)})

	# rule: R-thread-3
	@on_site
	@given(
		RECORDS,
		st.none() | numbers,
		st.booleans(),
		st.booleans(),
		us_numbers,
		st.dictionaries(names, messages, max_size=3),
	)
	def test_a_thread_says_whether_and_to_whom_a_text_can_be_sent(
		self, doctype, number, enabled, stopped, main, replies
	):
		self.phone_settings(sms_enabled=int(enabled), sms_number=main)
		name = self.new_record(doctype, mobile_no=number)
		if stopped and number:
			opt_out.opt_out(number, "Manual")
		for title, body in replies.items():
			frappe.new_doc("SMS Saved Reply", title=title, body=body).insert()
		thread = api.get_thread(doctype, name)
		self.assertEqual(
			(thread["enabled"], thread["from_number"], thread["to_number"]), (enabled, main, number)
		)
		self.assertEqual(thread["opted_out"], bool(stopped and number))
		self.assertEqual({reply.title: reply.body for reply in thread["saved_replies"]}, replies)

	# rule: R-thread-4
	@on_site
	@given(RECORDS, st.lists(st.lists(images("image/png"), max_size=2), min_size=1, max_size=3))
	def test_each_text_shows_its_own_pictures_and_sender(self, doctype, pictures):
		name = self.new_record(doctype)
		expected = {}
		for contents in pictures:
			text = save_text(doctype, name, direction="Outgoing", sent_by="Administrator")
			attached = {"attached_to_doctype": "SMS Message", "attached_to_name": text, "is_private": 1}
			files = [
				frappe.new_doc("File", file_name="a.png", content=content, **attached).insert()
				for content in contents
			]
			expected[text] = [file.file_url for file in files]
		messages = api.get_thread(doctype, name)["messages"]
		self.assertEqual({m.name: [file.file_url for file in m.media] for m in messages}, expected)
		self.assertEqual({m.sent_by_name for m in messages}, {frappe.utils.get_fullname("Administrator")})

	# rule: R-thread-5
	@on_site
	@given(RECORDS, texts)
	def test_only_people_who_can_read_the_record_see_its_texts(self, doctype, texts):
		name = self.new_record(doctype)
		self.save_texts(doctype, name, texts)
		with self.as_user(self.new_user(OUTSIDER)), self.assertRaises(frappe.PermissionError):
			api.get_thread(doctype, name)
		with self.assertRaises(frappe.ValidationError):
			api.get_thread("User", "Administrator")

	# rule: R-activity-1
	@on_site
	@given(RECORDS, texts, texts, numbers)
	def test_the_activity_tab_shows_the_texts_newest_first(self, doctype, texts, others, number):
		name, other = self.new_record(doctype), self.new_record(doctype)
		saved = self.save_texts(doctype, name, texts, number)
		self.save_texts(doctype, other, others, number)
		activities = get_activities(name)[0]
		shown = [a for a in activities if a["activity_type"] == "attachment_log"]
		self.assertCountEqual([a["name"] for a in shown], saved)
		lines = {a["name"]: a for a in shown}
		labels = {"Incoming": set(), "Outgoing": set()}
		for text, (moment, direction, body) in zip(saved, texts, strict=True):
			line = lines[text]
			self.assertEqual(get_datetime(line["creation"]), moment)
			if direction == "Outgoing":
				self.assertEqual(line["owner"], "Administrator")
			else:
				digits = "".join(filter(str.isdigit, line["owner"]))
				self.assertGreaterEqual(len(digits), 10)
				self.assertTrue(number.endswith(digits), line["owner"])
			# A text with only pictures has no words, and its line still says something.
			self.assertTrue(line["data"]["file_name"])
			if body:
				self.assertEqual(line["data"]["file_name"], body)
			labels[direction].add(line["data"]["type"])
		self.assertTrue(labels["Incoming"].isdisjoint(labels["Outgoing"]), labels)
		moments = [get_datetime(activity["creation"]) for activity in activities]
		self.assertEqual(moments, sorted(moments, reverse=True))
		self.assertGreater(len(activities), len(texts))
