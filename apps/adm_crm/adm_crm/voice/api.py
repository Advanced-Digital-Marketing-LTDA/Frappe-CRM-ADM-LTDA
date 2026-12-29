"""Incoming calls forwarded to SAS, the answering service, and logged once in Frappe CRM.

Frappe CRM's own incoming-call handler rings sales staff in the browser. A business that sends every
incoming call to SAS points its numbers' voice webhook here instead: the call is logged
with CRM's call-log code (linked to the caller's lead or deal) and Twilio dials the business's SAS number.
"""

import frappe
from crm.integrations.twilio.api import create_call_log
from crm.integrations.twilio.twilio_handler import Twilio, TwilioCallDetails
from frappe import _
from frappe.utils import now_datetime, validate_phone_number
from twilio.twiml.voice_response import Dial, VoiceResponse
from werkzeug.wrappers import Response

from adm_crm import twilio_account
from adm_crm.phone import to_e164

# A caller who hides their number arrives as a word such as "anonymous", which a call log does not accept as a
# number. They are logged under the number Twilio used for them before: ANONYMOUS typed on a phone's keys.
WITHHELD_NUMBER = "+266696687"


@frappe.whitelist(allow_guest=True, methods=["POST"])
def incoming() -> Response:
	"""Twilio "A call comes in" webhook for the business numbers."""
	args = twilio_account.validate_webhook()
	forward_to = sas_number(args.To)
	# Twilio can send the same call again; it is already logged then.
	if not frappe.db.exists("CRM Call Log", args.CallSid):
		caller = args.From if validate_phone_number(args.From) else WITHHELD_NUMBER
		create_call_log(TwilioCallDetails(args, call_from=caller))
	frappe.db.set_value("CRM Call Log", args.CallSid, "forwarded_to", forward_to)

	settings = frappe.get_cached_doc("ADM Phone Settings")
	twilio = Twilio.connect()
	recording = (
		{
			"record": "record-from-answer-dual",
			"recording_status_callback": twilio.get_recording_status_callback_url(),
			"recording_status_callback_event": "completed",
		}
		if twilio.settings.record_calls
		else {}
	)
	dial = Dial(
		action=twilio_account.webhook_url("adm_crm.voice.api.dial_status"),
		method="POST",
		timeout=settings.dial_timeout,
		**recording,
	)
	dial.number(forward_to)
	response = VoiceResponse()
	response.append(dial)
	return Response(response.to_xml(), mimetype="text/xml")


@frappe.whitelist(allow_guest=True, methods=["POST"])
def dial_status() -> Response:
	"""Twilio calls this when the forwarded leg to SAS ends: answered, busy, no answer or failed."""
	args = twilio_account.validate_webhook()
	if not frappe.db.exists("CRM Call Log", args.CallSid):
		frappe.throw(_("Call log not found"), frappe.DoesNotExistError)
	status = TwilioCallDetails.get_call_status(args.DialCallStatus)
	frappe.db.set_value(
		"CRM Call Log",
		args.CallSid,
		{
			"status": "Completed" if status == "Answered" else status,
			"duration": int(args.DialCallDuration or 0),
			"end_time": now_datetime(),
		},
	)
	return Response(VoiceResponse().to_xml(), mimetype="text/xml")


def sas_number(called_number: str) -> str:
	called = to_e164(called_number)
	for rule in frappe.get_cached_doc("ADM Phone Settings").forwarding_rules:
		if to_e164(rule.twilio_number) == called:
			return to_e164(rule.forward_to)
	frappe.throw(_("No SAS forwarding rule for {0} in ADM Phone Settings").format(called))
