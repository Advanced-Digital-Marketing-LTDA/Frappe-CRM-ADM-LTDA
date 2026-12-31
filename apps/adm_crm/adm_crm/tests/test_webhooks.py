import frappe
from hypothesis import given
from hypothesis import strategies as st
from twilio.request_validator import RequestValidator

from adm_crm import twilio_account
from adm_crm.tests.generators import messages, sids, us_numbers
from adm_crm.tests.site import HOST, SiteCase, on_site

WEBHOOKS = {
	"adm_crm.voice.api.incoming": "CallSid",
	"adm_crm.voice.api.dial_status": "CallSid",
	"adm_crm.sms.api.inbound": "MessageSid",
	"adm_crm.sms.api.status_callback": "MessageSid",
}
webhooks = st.sampled_from(sorted(WEBHOOKS))


class TestWebhooks(SiteCase):
	def written(self) -> list[int]:
		return [
			frappe.db.count(doctype) for doctype in ("SMS Message", "CRM Call Log", "CRM Lead", "SMS Opt Out")
		]

	def assert_refused(self, method, params, **options):
		before = self.written()
		with self.assertRaises(frappe.PermissionError):
			self.webhook(method, params, **options)
		self.assertEqual(self.written(), before)

	# rule: R-webhooks-1
	@on_site
	@given(webhooks, sids, st.lists(sids, min_size=2, max_size=2, unique=True), us_numbers, messages)
	def test_a_request_twilio_did_not_sign_is_refused(self, method, sid, tokens, sender, body):
		self.twilio_settings(token=tokens[0])
		params = {WEBHOOKS[method]: f"XX{sid}", "From": sender, "To": sender, "Body": body}
		self.assert_refused(method, params, signature="")
		self.assert_refused(method, params, sent={"Body": f"{body}!"})
		url = f"https://{HOST}/api/method/{method}"
		signed_by_another = RequestValidator(tokens[1]).compute_signature(
			url, {"AccountSid": self.account_sid, **params}
		)
		self.assert_refused(method, params, signature=signed_by_another)

	# rule: R-webhooks-2
	@on_site
	@given(webhooks, st.lists(sids, min_size=2, max_size=2, unique=True), us_numbers)
	def test_a_request_of_another_twilio_account_is_refused(self, method, accounts, sender):
		self.twilio_settings(sid=accounts[0])
		params = {WEBHOOKS[method]: f"XX{accounts[0]}", "From": sender, "To": sender}
		self.assert_refused(method, {**params, "AccountSid": f"AC{accounts[1]}"})
		self.assert_refused(method, {**params, "AccountSid": ""})

	# rule: R-webhooks-3
	@on_site
	@given(webhooks, sids)
	def test_a_webhook_cannot_be_opened_as_a_page(self, method, sid):
		self.twilio_settings()
		with self.assertRaises(frappe.PermissionError):
			self.webhook(method, {WEBHOOKS[method]: sid}, http="GET")

	# rule: R-webhooks-4
	@on_site
	@given(sids, sids)
	def test_twilio_is_used_with_the_account_in_the_crm_settings(self, sid, token):
		self.twilio_settings(sid=sid, token=token)
		client = twilio_account.client()
		self.assertEqual((client.username, client.password), (f"AC{sid}", token))
		self.assertEqual(twilio_account.auth(), (f"AC{sid}", token))
