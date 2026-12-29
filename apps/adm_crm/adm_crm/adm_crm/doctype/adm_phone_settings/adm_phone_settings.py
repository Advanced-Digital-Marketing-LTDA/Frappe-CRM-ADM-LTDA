import re

import frappe
from frappe import _
from frappe.model.document import Document

from adm_crm.phone import to_e164

# The shortest time Twilio lets a forwarded call ring.
MIN_DIAL_TIMEOUT = 5


class ADMPhoneSettings(Document):
	def validate(self):
		if self.sms_number:
			self.sms_number = to_e164(self.sms_number)
		self.messaging_service_sid = (self.messaging_service_sid or "").strip()
		if self.messaging_service_sid and not re.fullmatch(r"MG[0-9a-f]{32}", self.messaging_service_sid):
			frappe.throw(_("A Messaging Service SID is MG followed by 32 letters and digits, as Twilio shows it"))
		if (self.dial_timeout or 0) < MIN_DIAL_TIMEOUT:
			frappe.throw(_("Ring SAS for at least {0} seconds").format(MIN_DIAL_TIMEOUT))
		seen = set()
		for rule in self.forwarding_rules:
			rule.twilio_number = to_e164(rule.twilio_number)
			rule.forward_to = to_e164(rule.forward_to)
			if rule.forward_to == rule.twilio_number:
				frappe.throw(_("{0} cannot forward to itself").format(rule.twilio_number))
			if rule.twilio_number in seen:
				frappe.throw(_("{0} has more than one forwarding rule").format(rule.twilio_number))
			seen.add(rule.twilio_number)
