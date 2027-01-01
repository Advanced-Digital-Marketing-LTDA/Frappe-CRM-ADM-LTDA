"""The base of the tests that use a site."""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode
from xml.etree import ElementTree

import frappe
from frappe.handler import execute_cmd
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime
from frappe.utils.password import set_encrypted_password
from hypothesis import HealthCheck, settings
from twilio.request_validator import RequestValidator
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request, Response

HOST = "crm.example.com"
PHONE_SETTINGS = "ADM Phone Settings"
TWILIO_SETTINGS = "CRM Twilio Settings"

# A site is slower than the time limits Hypothesis has for one example.
on_site = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])


class SiteCase(IntegrationTestCase):
	"""Undoes what each generated example writes to the site.

	An example runs in one database transaction that is rolled back at its end. What it commits meanwhile is kept
	from its own later rollbacks, by a savepoint, but not from that one.
	"""

	def setUp(self):
		super().setUp()
		frappe.db.commit()
		self.events = []
		self.jobs = []
		self.enterContext(patch.object(frappe.db, "commit", self.commit))
		self.enterContext(patch.object(frappe.db, "rollback", self.rollback))
		self.enterContext(patch.object(frappe, "publish_realtime", self.publish))
		self.enterContext(patch.object(frappe, "enqueue", self.enqueue))

	def setup_example(self):
		frappe.db.savepoint("example")
		frappe.db.savepoint("committed")
		self.started = now_datetime()
		self.events.clear()
		self.jobs.clear()

	def teardown_example(self, _example):
		frappe.set_user("Administrator")
		for name in frappe.get_all("File", {"creation": (">=", self.started), "is_folder": 0}, pluck="name"):
			Path(frappe.get_doc("File", name).get_full_path()).unlink(missing_ok=True)
		self.rollback(save_point="example")
		for doctype in (PHONE_SETTINGS, TWILIO_SETTINGS):
			frappe.clear_document_cache(doctype, doctype)
		frappe.clear_messages()
		frappe.local.request = None

	def commit(self, *, chain=False):
		frappe.db.before_commit.run()
		frappe.db.savepoint("committed")
		frappe.db.value_cache.clear()
		frappe.db.after_commit.run()

	def rollback(self, *, save_point="committed", chain=False):
		frappe.db.before_commit.reset()
		frappe.db.after_commit.reset()
		frappe.db.sql(f"rollback to savepoint {save_point}")
		frappe.db.value_cache.clear()

	def publish(self, event=None, message=None, **options):
		self.events.append((event, message, options))

	def enqueue(self, method, **options):
		self.jobs.append((method, options))

	def phone_settings(self, **values) -> None:
		doc = frappe.get_doc(PHONE_SETTINGS)
		doc.update({"dial_timeout": 30, "forwarding_rules": [], **values})
		doc.save()

	def twilio_settings(self, sid: str = "f" * 32, token: str = "token", record_calls: bool = False) -> None:
		"""Saved without the CRM's own check, which asks Twilio whether the account exists."""
		values = {"enabled": 1, "account_sid": f"AC{sid}", "record_calls": int(record_calls), "api_key": "SK"}
		frappe.db.set_single_value(TWILIO_SETTINGS, values)
		for field in ("auth_token", "api_secret"):
			set_encrypted_password(TWILIO_SETTINGS, TWILIO_SETTINGS, token, field)
			frappe.db.set_single_value(TWILIO_SETTINGS, field, "*" * len(token))
		frappe.clear_document_cache(TWILIO_SETTINGS, TWILIO_SETTINGS)
		self.account_sid, self.auth_token = f"AC{sid}", token

	def webhook(
		self,
		method: str,
		params: dict,
		signature: str | None = None,
		sent: dict | None = None,
		http: str = "POST",
	):
		"""Calls a method as Twilio does: with no user, over HTTP, signed. `sent` is what arrives if it differs."""
		params = {"AccountSid": self.account_sid, **params}
		url = f"https://{HOST}/api/method/{method}"
		signed = RequestValidator(self.auth_token).compute_signature(url, params)
		headers = {
			"X-Twilio-Signature": signed if signature is None else signature,
			"X-Forwarded-Proto": "https",
		}
		return self.request(method, http, form={**params, **(sent or {})}, headers=headers)

	def answer(self, method: str, params: dict) -> ElementTree.Element:
		"""What a webhook tells Twilio to do. Twilio only follows an answer that is XML."""
		response = self.webhook(method, params)
		self.assertIsInstance(response, Response)
		self.assertEqual(response.mimetype, "text/xml")
		return ElementTree.fromstring(response.get_data(as_text=True))

	def request(
		self,
		method: str,
		http: str = "GET",
		query: dict | None = None,
		form: dict | None = None,
		headers: dict | None = None,
		user: str = "Guest",
	):
		"""Calls a method over HTTP, as a visitor who is not signed in unless a user is given."""
		builder = EnvironBuilder(
			f"/api/method/{method}",
			f"https://{HOST}",
			method=http,
			query_string=urlencode(query or {}),
			data=form,
			headers=headers,
		)
		with self.as_user(user):
			frappe.local.request = Request(builder.get_environ())
			frappe.local.form_dict = frappe._dict({"cmd": method, **(query or {}), **(form or {})})
			return execute_cmd(method)

	@contextmanager
	def as_user(self, user: str):
		before = frappe.session.user
		frappe.set_user(user)
		try:
			yield
		finally:
			frappe.set_user(before)

	def new_user(self, email: str, *roles: str) -> str:
		user = frappe.new_doc("User", email=email, first_name="Test", send_welcome_email=0)
		for role in roles:
			user.append("roles", {"role": role})
		return user.insert().name

	def new_lead(self, **values) -> str:
		return frappe.new_doc("CRM Lead", **{"first_name": "Test", **values}).insert().name

	def new_deal(self, **values) -> str:
		return frappe.new_doc("CRM Deal", **values).insert().name

	def new_record(self, doctype: str, **values) -> str:
		"""A lead or a deal with a mobile number, if one is given."""
		if doctype == "CRM Lead":
			return self.new_lead(**values)
		contact = frappe.new_doc("Contact", first_name="Test")
		if values.get("mobile_no"):
			contact.append("phone_nos", {"phone": values["mobile_no"], "is_primary_mobile_no": 1})
		contact.insert()
		return self.new_deal(contacts=[{"contact": contact.name, "is_primary": 1}])
