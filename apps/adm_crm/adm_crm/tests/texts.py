"""What the tests of texts share."""

import frappe
from hypothesis import strategies as st

from adm_crm.tests.generators import numbers

RECORDS = st.sampled_from(["CRM Lead", "CRM Deal"])
STATUSES = (
	"accepted",
	"scheduled",
	"queued",
	"sending",
	"sent",
	"delivered",
	"undelivered",
	"failed",
	"read",
	"canceled",
)
STAFF = "texts-staff@example.com"
OUTSIDER = "texts-outsider@example.com"

people = st.lists(numbers, min_size=2, max_size=2, unique=True)


def save_text(doctype: str | None = None, name: str | None = None, **values) -> str:
	"""A text on a record, saved without Twilio."""
	defaults = {"direction": "Incoming", "status": "Received", "sent_on": frappe.utils.now_datetime()}
	reference = {"reference_doctype": doctype, "reference_name": name}
	return frappe.new_doc("SMS Message", **{**defaults, **reference, **values}).insert().name


def reloaded(case) -> set[tuple[str, str]]:
	"""The records whose open pages were told to reload their texts, once the texts are saved."""
	return {
		(message["reference_doctype"], message["reference_name"])
		for event, message, options in case.events
		if event == "adm_sms"
		and options["after_commit"]
		and (options["doctype"], options["docname"]) == tuple(message.values())
	}


class Twilio:
	"""Twilio's API for sending a text."""

	def __init__(self, sid: str, status: str = "queued", error: int | None = None):
		self.sid, self.status, self.error = f"SM{sid}", status, error
		self.sent = []

	def __call__(self, request):
		self.sent.append(request.form)
		if self.error:
			return 400, {"code": self.error, "message": f"Refused {self.sid}", "status": 400}
		return 201, {"sid": self.sid, "status": self.status}
