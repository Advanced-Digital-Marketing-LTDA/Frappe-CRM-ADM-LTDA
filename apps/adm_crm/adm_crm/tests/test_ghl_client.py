"""How the import reads GoHighLevel's API."""

import time
from unittest.mock import patch

from frappe.tests import IntegrationTestCase
from hypothesis import given, settings
from hypothesis import strategies as st

from adm_crm.ghl_import import GHL
from adm_crm.tests.gohighlevel import LOCATION, Location
from adm_crm.tests.web import internet

API = "services.leadconnectorhq.com"
unlimited = settings(deadline=None)
# Around the size of a page, 100.
sizes = st.integers(0, 3).flatmap(
	lambda pages: st.integers(max(pages * 100 - 2, 0), pages * 100 + 2)
) | st.integers(0, 350)


def numbered(count: int) -> list[dict]:
	return [{"id": str(number)} for number in range(count)]


class TestGHL(IntegrationTestCase):
	# rule: R-ghl-1
	@unlimited
	@given(sizes, sizes, sizes, sizes)
	def test_every_page_of_a_list_is_read_once_and_in_order(self, contacts, deals, texts, calls):
		location = Location(numbered(contacts), numbered(deals), texts=numbered(texts), calls=numbered(calls))
		client = GHL("token", LOCATION)
		with internet(location.answer):
			self.assertEqual(list(client.contact_ids()), [contact["id"] for contact in location.contacts])
			self.assertEqual(list(client.opportunities()), location.opportunities)
			self.assertEqual(list(client.messages("SMS")), location.texts)
			self.assertEqual(list(client.messages("Call")), location.calls)
		pages = [
			(request.path, sorted(request.query.items()), request.method == "POST" and request.json)
			for request in location.asked
		]
		self.assertTrue(all(page not in pages[:number] for number, page in enumerate(pages)))

	# rule: R-ghl-2
	@unlimited
	@given(st.text("abc123-", min_size=5, max_size=30), st.text("abc123", min_size=5, max_size=20))
	def test_each_request_is_signed_in_and_about_the_location(self, token, location_id):
		location = Location(numbered(1), numbered(1), texts=numbered(1), calls=numbered(1))
		client = GHL(token, location_id)
		with internet(location.answer):
			for read in (
				client.contact_ids(),
				client.opportunities(),
				client.messages("SMS"),
				client.pipelines(),
				client.custom_fields(),
			):
				list(read)
		for request in location.asked:
			self.assertEqual((request.host, request.headers["Authorization"]), (API, f"Bearer {token}"))
			self.assertRegex(request.headers["Version"], r"^\d{4}-\d\d-\d\d$")
			sent = [
				request.path,
				*request.query.values(),
				*(request.json.values() if request.method == "POST" else []),
			]
			self.assertTrue(any(location_id in str(value) for value in sent))

	# rule: R-ghl-3
	@unlimited
	@given(st.lists(st.none() | st.integers(1, 120), max_size=8))
	def test_a_busy_service_is_asked_again_after_the_time_it_gives(self, waits):
		left = list(waits)

		def answer(_request):
			if not left:
				return 200, {"pipelines": []}
			wait = left.pop(0)
			return 429, {}, {} if wait is None else {"Retry-After": str(wait)}

		with internet(answer), patch.object(time, "sleep") as sleep:
			if len(waits) < 6:
				self.assertEqual(GHL("token", LOCATION).pipelines(), [])
			else:
				with self.assertRaisesRegex(RuntimeError, "429"):
					GHL("token", LOCATION).pipelines()
		slept = [call.args[0] for call in sleep.call_args_list]
		self.assertEqual(len(slept), min(len(waits), 6))
		self.assertTrue(
			all(wait == asked if asked else wait > 0 for wait, asked in zip(slept, waits, strict=False))
		)
