import frappe
from crm.api.activities import get_activities as crm_get_activities
from frappe import _
from frappe.utils import get_datetime

from adm_crm.phone import to_national
from adm_crm.sms.api import thread_messages


@frappe.whitelist()
def get_activities(name: str):
	"""Frappe CRM's Activity timeline of a lead or deal, with its texts added.

	A text is shown with the line layout CRM uses for attachments: "<who> sent a text: <message>".
	"""
	result = crm_get_activities(name)
	doctype = "CRM Deal" if frappe.db.exists("CRM Deal", name) else "CRM Lead"
	activities = result[0]
	for message in thread_messages(doctype, name):
		outgoing = message.direction == "Outgoing"
		# A text imported from GoHighLevel has no number when its contact has none.
		sender = to_national(message.from_number) if message.from_number else _("Unknown number")
		activities.append(
			{
				"name": message.name,
				"activity_type": "attachment_log",
				"creation": message.sent_on,
				"owner": message.sent_by if outgoing else sender,
				"data": {
					"type": "sent a text:" if outgoing else "texted:",
					"file_name": message.body or "(picture)",
					"file_url": None,
					"is_private": 0,
				},
				"is_lead": message.reference_doctype == "CRM Lead" and doctype == "CRM Deal",
			}
		)
	activities.sort(key=lambda activity: get_datetime(activity["creation"]), reverse=True)
	return result
