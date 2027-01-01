import time
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import frappe
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.sms import api, opt_out
from adm_crm.tests.generators import images, messages, sids, two_numbers, us_numbers
from adm_crm.tests.site import SiteCase, on_site
from adm_crm.tests.texts import OUTSIDER, RECORDS, STAFF, Twilio, reloaded
from adm_crm.tests.web import internet

UNSUBSCRIBED = 21610  # Twilio's error for a recipient who replied STOP
LINK_LIFE = 3600  # seconds that Twilio can fetch a picture
MEDIA = "adm_crm.sms.api.media"


class SendCase(SiteCase):
	def texting(self, **values) -> None:
		self.twilio_settings()
		self.phone_settings(**{"sms_enabled": 1, "sms_number": "+18325550100", **values})

	def picture(self, content: bytes, private: int = 1, **values) -> str:
		return (
			frappe.new_doc("File", file_name="a.png", is_private=private, content=content, **values)
			.insert()
			.file_url
		)

	def assert_not_sent(self, error, *args, **values) -> None:
		twilio, before = Twilio("0" * 32), frappe.db.count("SMS Message")
		with internet(twilio), self.assertRaises(error):
			api.send(*args, **values)
		self.assertEqual((twilio.sent, frappe.db.count("SMS Message")), ([], before))


class TestTextsSent(SendCase):
	# rule: R-sent-1
	@on_site
	@given(
		RECORDS,
		two_numbers(us_numbers),
		messages,
		sids,
		st.none() | sids,
		st.sampled_from(["queued", "accepted"]),
	)
	def test_a_text_goes_to_the_mobile_number_and_on_the_record(
		self, doctype, numbers, body, sid, service, status
	):
		service = service and f"MG{service}"
		self.texting(sms_number=numbers[1], messaging_service_sid=service)
		name = self.new_record(doctype, mobile_no=numbers[0])
		self.new_user(STAFF, "Sales Manager")
		twilio = Twilio(sid, status)
		with internet(twilio), self.as_user(STAFF):
			shown = api.send(doctype, name, f"  {body} ")
		[sent] = map(dict, twilio.sent)
		self.assertEqual(
			urlsplit(sent.pop("StatusCallback")).path, "/api/method/adm_crm.sms.api.status_callback"
		)
		by_service = {"MessagingServiceSid": service} if service else {}
		self.assertEqual(sent, {"To": numbers[0], "From": numbers[1], "Body": body.strip(), **by_service})
		saved = frappe.get_doc("SMS Message", {"message_sid": f"SM{sid}"})
		self.assertEqual(
			(saved.reference_doctype, saved.reference_name, saved.sent_by), (doctype, name, STAFF)
		)
		self.assertEqual(
			(saved.from_number, saved.to_number, saved.body), (numbers[1], numbers[0], body.strip())
		)
		self.assertEqual((saved.direction, saved.status.lower(), saved.num_media), ("Outgoing", status, 0))
		self.assertEqual((shown["name"], shown["status"]), (saved.name, saved.status))
		self.assertEqual(reloaded(self), {(doctype, name)})

	# rule: R-sent-2
	@on_site
	@given(RECORDS, us_numbers, messages, sids, st.just(UNSUBSCRIBED) | st.integers(20001, 63999))
	def test_a_text_twilio_refuses_stays_on_the_record_as_failed(self, doctype, number, body, sid, error):
		self.texting()
		name = self.new_record(doctype, mobile_no=number)
		frappe.db.commit()
		with internet(Twilio(sid, error=error)), self.assertRaisesRegex(frappe.ValidationError, sid):
			api.send(doctype, name, body)
		frappe.db.rollback()  # as Frappe does with a request that fails
		[saved] = frappe.get_all(
			"SMS Message", {"reference_name": name}, ["status", "error_code", "error_message", "body"]
		)
		self.assertEqual((saved.status, saved.error_code, saved.body), ("Failed", str(error), body.strip()))
		self.assertIn(sid, saved.error_message)
		self.assertEqual(opt_out.is_opted_out(number), error == UNSUBSCRIBED)
		self.assertEqual(reloaded(self), {(doctype, name)})

	# rule: R-sent-3
	@on_site
	@given(RECORDS, us_numbers, messages, st.sampled_from(["", " ", "\n\t"]))
	def test_a_text_that_cannot_be_sent_is_not_sent_or_saved(self, doctype, number, body, empty):
		self.texting()
		name = self.new_record(doctype, mobile_no=number)
		without_number = self.new_record(doctype)
		self.assert_not_sent(frappe.ValidationError, doctype, name, empty)
		self.assert_not_sent(frappe.ValidationError, doctype, without_number, body)
		self.assert_not_sent(frappe.ValidationError, "User", "Administrator", body)
		self.texting(sms_enabled=0)
		self.assert_not_sent(frappe.ValidationError, doctype, name, body)

	# rule: R-sent-4
	@on_site
	@given(RECORDS, us_numbers, messages, sids)
	def test_a_number_that_replied_stop_is_not_texted(self, doctype, number, body, sid):
		self.texting()
		name = self.new_record(doctype, mobile_no=number)
		opt_out.apply_reply(number, "STOP")
		self.assert_not_sent(frappe.ValidationError, doctype, name, body)
		opt_out.apply_reply(number, "START")
		twilio = Twilio(sid)
		with internet(twilio):
			api.send(doctype, name, body)
		self.assertEqual(len(twilio.sent), 1)

	# rule: R-sent-5
	@on_site
	@given(RECORDS, us_numbers, messages)
	def test_only_people_who_can_change_the_record_can_text_it(self, doctype, number, body):
		self.texting()
		name = self.new_record(doctype, mobile_no=number)
		with self.as_user(self.new_user(OUTSIDER)):
			self.assert_not_sent(frappe.PermissionError, doctype, name, body)


class TestPicturesSent(SendCase):
	def follow(self, link: str, **changes):
		"""Opens a link to a picture as Twilio does."""
		url = urlsplit(link)
		self.assertEqual(url.path, f"/api/method/{MEDIA}")
		return self.request(MEDIA, query={**dict(parse_qsl(url.query)), **changes})

	# rule: R-pictures-1
	@on_site
	@given(RECORDS, us_numbers, st.just("") | messages, sids, images("image/png"))
	def test_twilio_can_fetch_the_picture_of_a_text(self, doctype, number, body, sid, content):
		self.texting()
		name = self.new_record(doctype, mobile_no=number)
		url = self.picture(content)
		twilio = Twilio(sid)
		with internet(twilio):
			saved = api.send(doctype, name, body, url)
		[link] = [value for key, value in twilio.sent[0] if key == "MediaUrl"]
		response = self.follow(link)
		self.assertEqual(
			(response.status_code, response.get_data(), response.mimetype), (200, content, "image/png")
		)
		self.assertIn("no-store", response.headers["Cache-Control"])
		attached = {"attached_to_doctype": "SMS Message", "attached_to_name": saved["name"]}
		self.assertEqual(
			frappe.get_all("File", attached, ["file_url", "is_private"]), [{"file_url": url, "is_private": 1}]
		)
		self.assertEqual(saved["num_media"], 1)

	# rule: R-pictures-2
	@on_site
	@given(images("image/png"), st.integers(0, 2 * LINK_LIFE), st.integers(1, 10**6))
	def test_a_link_stops_working_after_an_hour(self, content, age, longer):
		link = api.media_link(self.picture(content))
		with patch.object(time, "time", return_value=time.time() + age):
			if age < LINK_LIFE - 60:
				self.assertEqual(self.follow(link).get_data(), content)
			elif age > LINK_LIFE:
				with self.assertRaises(frappe.PermissionError):
					self.follow(link)
		expires = int(dict(parse_qsl(urlsplit(link).query))["expires"])
		with self.assertRaises(frappe.PermissionError):
			self.follow(link, expires=str(expires + longer))

	# rule: R-pictures-3
	@on_site
	@given(
		st.lists(images("image/png"), min_size=2, max_size=2, unique=True),
		sids,
		st.sampled_from(["", "-1", "soon"]),
	)
	def test_a_link_opens_only_its_own_picture(self, contents, signature, expires):
		link, other = api.media_link(self.picture(contents[0])), self.picture(contents[1])
		for changes in (
			{"file_url": other},
			{"signature": signature * 2},
			{"signature": ""},
			{"expires": expires},
		):
			with self.assertRaises(frappe.PermissionError):
				self.follow(link, **changes)

	# rule: R-pictures-3
	@on_site
	@given(sids, images("image/png"))
	def test_a_link_to_a_picture_that_is_gone_or_public_finds_nothing(self, name, content):
		for url in (f"/private/files/{name}.png", self.picture(content, private=0)):
			with self.assertRaises(frappe.DoesNotExistError):
				self.follow(api.media_link(url))

	# rule: R-pictures-4
	@on_site
	@given(
		RECORDS,
		us_numbers,
		messages,
		sids,
		st.lists(images("image/png"), min_size=3, max_size=3, unique=True),
	)
	def test_only_a_private_picture_the_sender_can_read_is_sent(self, doctype, number, body, sid, contents):
		self.texting()
		name = self.new_record(doctype, mobile_no=number)
		public, hidden = self.picture(contents[0], private=0), self.picture(contents[1])
		self.assert_not_sent(frappe.ValidationError, doctype, name, body, public)
		self.assert_not_sent(frappe.ValidationError, doctype, name, body, f"{hidden}x")
		with self.as_user(self.new_user(STAFF, "Sales Manager")), internet(Twilio(sid)):
			self.assert_not_sent(frappe.PermissionError, doctype, name, body, hidden)
			api.send(doctype, name, body, self.picture(contents[2]))
