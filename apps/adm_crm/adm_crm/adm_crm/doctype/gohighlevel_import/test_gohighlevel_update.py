"""What a second import does to the records of the first, over random GoHighLevel locations and CRM edits."""

import copy
import random
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from adm_crm.adm_crm.doctype.gohighlevel_import import gohighlevel_import as screen
from adm_crm.adm_crm.doctype.gohighlevel_import import test_gohighlevel_import as base

ROUNDS = 6
USER = "ghltest-owner@example.com"
FIELDS = {
	"CRM Lead": ["first_name", "last_name", "email", "mobile_no", "organization", "website", "source", "lead_owner"],
	"Contact": ["first_name", "last_name", "company_name", "email_id", "mobile_no", "phone"],
	"CRM Deal": ["organization", "deal_value", "status", "lost_reason", "lost_notes", "deal_owner", "source"],
	"FCRM Note": ["title", "content"],
}
LOGGED = [*FIELDS, "SMS Message", "CRM Call Log", "File", "SMS Opt Out", "CRM Organization", "CRM Lead Source"]


def text() -> str:
	return "".join(random.choices("aZ é'\"&<>/,-9", k=random.randint(1, 12)))


def person() -> str:
	"""Frappe names a contact after the person and accepts no < or > in a name, nor a lead named only with spaces."""
	return text().replace("<", "").replace(">", "") + random.choice("aZé")


def maybe(value):
	return random.choice([value, value, value, None, ""])


def phone() -> str:
	return f"+1713555{random.randint(0, 9999):04}"


def email() -> str:
	return f"ghltest-{random.randint(0, 10**9)}@example.com"


def company() -> str:
	return f"Ghltest {random.choice('ABCD')}"


def random_location() -> dict:
	"""The state of a location whose people and deals always have the same IDs."""
	contacts, opportunities = {}, []
	deal_contacts = random.sample(["ghltest-deal-1", "ghltest-deal-2"] * 2, 4)
	for contact_id in ("ghltest-lead-1", "ghltest-lead-2", "ghltest-deal-1", "ghltest-deal-2"):
		contacts[contact_id] = {
			"id": contact_id,
			"firstName": maybe(person()),
			"lastName": maybe(person()),
			"email": maybe(email()),
			"phone": maybe(phone()),
			"companyName": maybe(company()),
			"website": maybe("ghltest.example.com"),
			"source": maybe(company()),
			"assignedTo": random.choice([None, "ghltest-user"]),
			"tags": random.sample(["ghltest-a", "ghltest-b", "ghltest-c"], random.randint(0, 3)),
			"customFields": [{"id": "field-1", "value": maybe(text())}],
		}
		if "deal" in contact_id:
			opportunities += [
				{
					"id": f"{contact_id}-{number}",
					"contactId": deal_contacts.pop(),
					"name": maybe(text()),
					"monetaryValue": random.choice([None, 0, random.randint(1, 10**6) / 100]),
					"status": random.choice(["open", "won", "lost", "abandoned"]),
					"pipelineStageId": "stage-1",
					"updatedAt": str(number),
				}
				for number in (1, 2)
			]
	return {"contacts": contacts, "opportunities": opportunities, "note": f"<p>{text()}</p><b>{random.random()}</b>"}


class TestGoHighLevelUpdate(IntegrationTestCase):
	run_import = base.TestGoHighLevelImport.run_import

	def setUp(self):
		if not frappe.db.exists("User", USER):
			frappe.new_doc("User", email=USER, first_name="Ghltest", send_welcome_email=0).insert()
			frappe.db.commit()
		base.TestGoHighLevelImport.setUp(self)
		request = self.ghl.request
		self.owner_email = USER

		def with_owner(method, path, *args, **kwargs):
			return {"email": self.owner_email} if path.startswith("/users/") else request(method, path, *args, **kwargs)

		self.enterContext(patch.object(screen.GHL, "request", staticmethod(with_owner)))
		self.ghl.texts, self.ghl.calls = [], []

	def tearDown(self):
		base.TestGoHighLevelImport.tearDown(self)
		frappe.db.set_single_value(screen.DOCTYPE, "update_existing", 0)
		frappe.db.commit()

	def delete_imported(self):
		base.TestGoHighLevelImport.delete_imported(self)
		for doctype in ("CRM Organization", "CRM Lead Source"):
			frappe.db.delete(doctype, {"name": ("like", "Ghltest _")})
		frappe.db.delete(screen.LOG)
		frappe.db.commit()

	def import_location(self, location: dict, update: bool = False, dry_run: bool = False):
		vars(self.ghl).update(copy.deepcopy(location))
		frappe.db.set_single_value(screen.DOCTYPE, "update_existing", int(update))
		frappe.db.commit()
		frappe.db.delete(screen.LOG)
		return self.run_import(dry_run)

	def edit_in_the_crm(self) -> None:
		for doctype, field in (("CRM Lead", "mobile_no"), ("CRM Deal", "deal_value"), ("FCRM Note", "content")):
			for name in self.names(doctype)[:2]:
				value = {"mobile_no": phone(), "deal_value": random.randint(1, 999), "content": text()}[field]
				frappe.get_doc(doctype, name).update({field: value}).save()
		for name in self.names("CRM Deal"):
			deal = frappe.get_doc("CRM Deal", name)
			other = random.choice([contact for contact in self.names("Contact") if contact != deal.contacts[0].contact])
			deal.append("contacts", {"contact": other})
			deal.set_primary_contact(random.choice(deal.contacts).contact)
			if random.random() < 0.5:
				deal.append("contacts", {})  # the CRM saves a row without a contact
			deal.save()
		for name in self.names("Contact"):
			contact = frappe.get_doc("Contact", name)
			contact.update({"first_name": person() + "x"})
			for row in contact.phone_nos:
				row.update({flag: random.randint(0, 1) for flag in ("is_primary_mobile_no", "is_primary_phone")})
			if random.random() < 0.5:
				contact.append("phone_nos", {"phone": phone()})
			contact.save()
		frappe.db.commit()

	def names(self, doctype: str) -> list[str]:
		if doctype == "FCRM Note":
			records = [*self.names("CRM Lead"), *self.names("CRM Deal")]
			return frappe.get_all(doctype, {"reference_docname": ("in", records)}, pluck="name")
		if doctype == "File":  # without the runs' reports
			return frappe.get_all(doctype, {"attached_to_doctype": ("!=", screen.DOCTYPE)}, pluck="name")
		if doctype in FIELDS:
			return frappe.get_all(doctype, {"ghl_id": ("like", "ghltest-%")}, pluck="name")
		return frappe.get_all(doctype, pluck="name")

	def records(self) -> dict:
		"""The imported records by name."""
		return {
			(doctype, name): [doc.get(field) or "" for field in FIELDS[doctype]]
			+ [
				[(row.phone, row.is_primary_mobile_no, row.is_primary_phone) for row in doc.get("phone_nos") or []],
				[(row.email_id, row.is_primary) for row in doc.get("email_ids") or []],
				[
					(frappe.db.get_value("Contact", row.contact, "ghl_id"), row.is_primary)
					for row in doc.get("contacts") or []
				],
			]
			for doctype in FIELDS
			for name in self.names(doctype)
			for doc in [frappe.get_doc(doctype, name)]
		}

	def all_names(self) -> set:
		return {(doctype, name) for doctype in LOGGED for name in self.names(doctype)}

	def tags(self) -> dict:
		return {key: frappe.db.get_value(*key, "_user_tags") for key in self.records() if key[0] != "Contact"}

	def by_ghl_id(self) -> dict:
		"""The imported records by what identifies them in GoHighLevel, to compare two imports."""
		found = {}
		for (doctype, name), values in self.records().items():
			doc = frappe.get_doc(doctype, name)
			on = doctype == "FCRM Note" and frappe.db.get_value(doc.reference_doctype, doc.reference_docname, "ghl_id")
			found[doctype, doc.ghl_id or on] = values
		return found

	def logged(self, action: str) -> set:
		return {
			(line.record_type, line.record)
			for line in frappe.get_all(screen.LOG, {"action": action}, ["record_type", "record"])
		}

	def rounds(self):
		"""Two states of a location per round. A failing test's traceback shows both."""
		for _number in range(ROUNDS):
			self.delete_imported()
			before, after = random_location(), random_location()
			for contact_id, contact in after["contacts"].items():
				if random.random() < 0.5:
					contact.update({key: before["contacts"][contact_id][key] for key in ("email", "phone")})
			yield before, after

	def test_an_update_gives_what_a_first_import_would(self):
		for before, after in self.rounds():
			self.import_location(before)
			self.edit_in_the_crm()
			settings = self.import_location(after, update=True)
			self.assertEqual((settings.status, self.logged("Error")), ("Finished", set()))
			updated = self.by_ghl_id()
			for contact_id in ("ghltest-lead-1", "ghltest-lead-2"):
				person = after["contacts"][contact_id]
				sent = [person[key] or "" for key in ("lastName", "email", "phone", "companyName", "website", "source")]
				self.assertEqual([value.strip() for value in updated["CRM Lead", contact_id][1:7]], [v.strip() for v in sent])
			for deal in after["opportunities"]:
				self.assertEqual(updated["CRM Deal", deal["id"]][1] or 0, deal["monetaryValue"] or 0)

			self.import_location(after, update=True)
			self.assertEqual((self.by_ghl_id(), self.logged("Updated")), (updated, set()))

			self.delete_imported()
			self.import_location(after)
			fresh = self.by_ghl_id()
			# A note of custom fields that were all emptied stays, empty.
			emptied = {key: updated[key][1] for key in updated.keys() - fresh.keys()}
			self.assertEqual((emptied, {key: updated[key] for key in fresh}), (dict.fromkeys(emptied, ""), fresh))

	def test_without_the_option_existing_records_keep_their_values(self):
		for before, after in self.rounds():
			self.import_location(before)
			self.edit_in_the_crm()
			kept = self.records()
			self.import_location(after)
			now = self.records()
			self.assertEqual({key: now.get(key) for key in kept}, kept)

	def test_no_run_deletes_a_record(self):
		for before, after in self.rounds():
			self.import_location(before)
			existing = self.all_names()
			for contact_id in random.sample(list(after["contacts"]), 2):
				del after["contacts"][contact_id]
			self.ghl.note = ""
			self.import_location(after, update=random.random() < 0.8)
			self.assertEqual(existing - self.all_names(), set())

	def test_the_log_names_what_the_run_created_and_changed(self):
		for before, after in self.rounds():
			update = random.random() < 0.8
			old_names = self.all_names()
			self.import_location(before)
			names, old_tags = self.all_names(), self.tags()
			self.assertEqual({key for key in self.logged("Created") if key[0] in LOGGED}, names - old_names)
			self.edit_in_the_crm()
			values = self.records()

			self.import_location(after, update=update, dry_run=True)
			self.assertEqual((self.records(), frappe.db.count(screen.LOG)), (values, 0))

			self.import_location(after, update=update)
			new_names, new_values, new_tags = self.all_names(), self.records(), self.tags()
			changed = {key for key in values if new_values[key] != values[key] or new_tags.get(key) != old_tags.get(key)}
			self.assertEqual({key for key in self.logged("Created") if key[0] in LOGGED}, new_names - names)
			self.assertEqual(self.logged("Updated") & values.keys(), changed)

	def test_a_run_that_stops_has_logged_what_it_wrote_and_why_it_stopped(self):
		for before, _after in self.rounds():
			existing = self.all_names()
			reason = f"refused {random.random()}"
			notes = [[]] * random.randint(0, 3)
			with patch.object(screen.GHL, "notes", side_effect=[*notes, ConnectionError(reason)]):
				with self.assertRaises(ConnectionError):
					self.import_location(before)
			frappe.db.rollback()
			created = self.all_names() - existing
			self.assertEqual({key for key in self.logged("Created") if key[0] in LOGGED}, created)
			errors = frappe.get_all(screen.LOG, {"action": "Error"}, pluck="details")
			self.assertEqual([reason in error for error in errors], [True])

	def test_a_rejected_change_is_logged_and_leaves_only_its_record_as_it_was(self):
		for before, after in self.rounds():
			self.import_location(before)
			refused, other = random.sample(["ghltest-lead-1", "ghltest-lead-2"], 2)
			after["contacts"][refused]["email"] = f"no address {random.random()}"
			after["contacts"][other]["lastName"] = f"New {random.random()}"
			kept = self.by_ghl_id()["CRM Lead", refused]
			self.import_location(after, update=True)
			now = self.by_ghl_id()
			self.assertEqual(now["CRM Lead", refused], kept)
			self.assertEqual(now["CRM Lead", other][1], after["contacts"][other]["lastName"])
			name = frappe.db.get_value("CRM Lead", {"ghl_id": refused})
			errors = frappe.get_all(screen.LOG, {"action": "Error"}, pluck="details")
			self.assertEqual([name in error for error in errors], [True])

	def test_the_log_has_every_error_of_the_report(self):
		for before, _after in self.rounds():
			left = random.choice(list(before["contacts"]))
			before["contacts"][left]["email"] = f"no address {random.random()}"
			message = {"contactId": left, "messageType": "TYPE_SMS", "dateAdded": "2026-01-31T20:05:09.123Z"}
			self.ghl.texts = [{"id": f"ghltest-text-{number}", **message} for number in range(random.randint(0, 3))]
			self.import_location(before)
			report = frappe.db.get_single_value(screen.DOCTYPE, "report").splitlines()
			listed = [line.removeprefix("- Not moved: ") for line in report if line.startswith("- Not moved: ")]
			errors = frappe.get_all(screen.LOG, {"action": "Error"}, pluck="details")
			self.assertCountEqual(errors, listed)
			self.assertEqual(len(errors), 1 + bool(self.ghl.texts))

	def test_an_owner_without_a_crm_user_leaves_the_owner_as_it_is(self):
		for before, after in self.rounds():
			for location in (before, after):
				for contact in location["contacts"].values():
					contact["assignedTo"] = "ghltest-user"
			self.owner_email = USER
			self.import_location(before)
			self.owner_email = email()
			self.import_location(after, update=True)
			for doctype, field in (("CRM Lead", "lead_owner"), ("CRM Deal", "deal_owner")):
				owners = {frappe.db.get_value(doctype, name, field) for name in self.names(doctype)}
				self.assertEqual(owners, {USER})

	def test_a_logged_record_can_be_deleted(self):
		for before, _after in self.rounds():
			self.import_location(before)
			name = random.choice(self.names("FCRM Note"))
			frappe.delete_doc("FCRM Note", name)
			self.assertFalse(frappe.db.exists("FCRM Note", name))
