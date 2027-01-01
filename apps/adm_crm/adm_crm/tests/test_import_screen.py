from collections import Counter

import frappe
from bs4 import BeautifulSoup
from frappe.desk.doctype.tag.tag import DocTags
from hypothesis import given
from hypothesis import strategies as st

from adm_crm.adm_crm.doctype.gohighlevel_import import gohighlevel_import as screen
from adm_crm.tests.generators import images, us_numbers
from adm_crm.tests.gohighlevel import (
	FILES,
	Location,
	calls,
	contacts,
	plain,
	texts,
)
from adm_crm.tests.screen import ScreenCase, one_location, one_location_twice
from adm_crm.tests.site import on_site


class TestImportedRecords(ScreenCase):
	# rule: R-screen-1
	@on_site
	@given(
		one_location, texts("text", "contact-0", pictures=2), calls("call", "contact-0"), images("image/png")
	)
	def test_a_run_moves_the_location_and_logs_each_record(self, location, text, call, picture):
		location.texts, location.calls = [text], [call]
		location.files = dict.fromkeys(text["attachments"] or [], picture)
		before = self.written()
		shown = self.run_import(location)
		new = self.written() - before
		self.assertEqual((shown.status, shown.error), ("Finished", None))
		self.assertEqual(self.logged("Created"), new)
		created = Counter(doctype for doctype, _ in new)
		for doctype, count in created.items():
			self.assertIn(f"- {doctype}: {count}", shown.report.splitlines())
		deals = len(location.opportunities)
		# The CRM does not accept a call without a number.
		called = int(bool(location.contacts[0]["phone"]))
		moved = {
			"CRM Lead": 1 - deals,
			"Contact": deals,
			"CRM Deal": deals,
			"SMS Message": 1,
			"CRM Call Log": called,
		}
		self.assertEqual({doctype: created[doctype] for doctype in moved}, moved)
		record = ("CRM Deal" if deals else "CRM Lead", {"ghl_id": "deal-0-0" if deals else "contact-0"})
		name = frappe.db.get_value(*record)
		saved = frappe.get_doc("SMS Message", {"external_id": "text"})
		self.assertEqual((saved.reference_doctype, saved.reference_name), (record[0], name))
		self.assertEqual(
			frappe.db.get_value("CRM Call Log", "ghl-call", "reference_docname"), name if called else None
		)
		self.assertEqual("Not moved: Call call." in shown.report, not called)
		self.assertEqual(
			set(filter(None, (DocTags(record[0]).get_tags(name) or "").split(","))),
			set(location.contacts[0]["tags"]),
		)
		files = [frappe.get_doc("File", file) for doctype, file in new if doctype == "File"]
		self.assertEqual(len(files), len(text["attachments"] or []))
		self.assertTrue(all(file.is_private and file.get_content(encodings=[]) == picture for file in files))

	# rule: R-screen-2
	@on_site
	@given(one_location_twice, st.data())
	def test_an_update_gives_what_a_first_import_would_whatever_staff_changed(self, states, data):
		before, after = states
		self.run_import(before)
		self.edit_in_the_crm(data)
		names, edited = self.written(), self.imported()
		shown = self.run_import(after, update=True)
		self.assertEqual((shown.status, self.logged("Error")), ("Finished", set()))
		updated = self.imported()
		self.assertEqual(names - self.written(), set())
		changed = {key for key in edited if updated[key] != edited[key]}
		tagged = {
			line.record
			for line in frappe.get_all(screen.LOG, {"details": ("like", "Tag added%")}, ["record"])
		}
		logged = {name for _, name in self.logged("Updated")}
		self.assertEqual({name for name in logged - tagged}, {self.name_of(*key) for key in changed} - tagged)
		self.assertLessEqual({self.name_of(*key) for key in changed}, logged)

		self.run_import(after, update=True)
		self.assertEqual((self.imported(), self.logged("Updated")), (updated, set()))

		self.rollback(save_point="example")
		self.setup_example()
		self.run_import(after)
		fresh = self.imported()
		# A note of custom fields that were all emptied stays, empty.
		emptied = {updated[key][1] for key in updated.keys() - fresh.keys()}
		self.assertEqual((emptied - {""}, {key: updated[key] for key in fresh}), (set(), fresh))

	def name_of(self, doctype: str, ghl_id: str) -> str:
		if name := frappe.db.get_value(doctype, {"ghl_id": ghl_id}):
			return name
		on = frappe.db.get_value("CRM Lead", {"ghl_id": ghl_id}) or frappe.db.get_value(
			"CRM Deal", {"ghl_id": ghl_id}
		)
		return frappe.db.get_value("FCRM Note", {"reference_docname": on, "ghl_id": ("is", "not set")})

	def edit_in_the_crm(self, data) -> None:
		"""What staff can do to imported records between two runs."""
		for name in frappe.get_all("CRM Lead", {"ghl_id": ("is", "set")}, pluck="name"):
			frappe.get_doc("CRM Lead", name).update(
				{"mobile_no": data.draw(us_numbers), "lead_owner": None}
			).save()
		for name in frappe.get_all("FCRM Note", pluck="name"):
			frappe.get_doc("FCRM Note", name).update({"content": data.draw(plain)}).save()
		for name in frappe.get_all("CRM Deal", {"ghl_id": ("is", "set")}, pluck="name"):
			deal = frappe.get_doc("CRM Deal", name)
			other = frappe.new_doc("Contact", first_name="Other").insert()
			deal.append("contacts", {"contact": other.name})
			deal.set_primary_contact(data.draw(st.sampled_from([row.contact for row in deal.contacts])))
			if data.draw(st.booleans()):
				deal.append("contacts", {})  # the CRM saves a row without a contact
			deal.update({"deal_value": data.draw(st.integers(1, 999))}).save()
		for name in frappe.get_all("Contact", {"ghl_id": ("is", "set")}, pluck="name"):
			contact = frappe.get_doc("Contact", name)
			contact.first_name = data.draw(plain)
			for row in contact.phone_nos:
				row.update(
					{
						mark: int(data.draw(st.booleans()))
						for mark in ("is_primary_mobile_no", "is_primary_phone")
					}
				)
			if data.draw(st.booleans()):
				contact.append("phone_nos", {"phone": data.draw(us_numbers)})
			contact.save()

	# rule: R-screen-3
	@on_site
	@given(one_location, texts("text", "contact-0", pictures=2), images("image/png"), st.booleans())
	def test_a_dry_run_counts_what_a_run_would_do_without_writing(self, location, text, picture, update):
		location.texts = [text]
		before = self.written()
		dry = self.run_import(location, dry_run=True, update=update)
		self.assertEqual(
			(dry.status, dry.dry_run, self.written(), frappe.db.count(screen.LOG)), ("Finished", 1, before, 0)
		)
		self.assertFalse(any(request.host == FILES for request in location.asked))
		location.files = dict.fromkeys(text["attachments"] or [], picture)
		self.run_import(location)
		created = Counter(doctype for doctype, _ in self.logged("Created"))
		for doctype in ("CRM Lead", "Contact", "CRM Deal", "FCRM Note", "SMS Message", "File"):
			self.assertEqual(
				f"- {doctype}: {created[doctype]}" in dry.report.splitlines(), created[doctype] > 0
			)

		now = self.imported()
		location.contacts[0]["lastName"] = "Changed"
		dry = self.run_import(location, dry_run=True, update=True)
		self.assertEqual((self.imported(), frappe.db.count(screen.LOG)), (now, 0))
		self.assertIn(
			f"- {'contacts' if location.opportunities else 'leads'}: 1",
			dry.report.partition("## Updated")[2].partition("##")[0],
		)

	# rule: R-screen-4
	@on_site
	@given(
		contacts("contact", name=plain),
		st.sampled_from(["<script>{}</script>", '<img src="x" onerror="{}">']),
		plain,
	)
	def test_scripts_in_a_note_do_not_reach_the_crm(self, contact, script, words):
		body = f"<p>{frappe.utils.escape_html(words)}</p>{script.format('alert(1)')}<b>end</b>"
		note = {"id": "note", "body": body, "dateAdded": "2026-01-02T00:00:00Z"}
		self.run_import(Location([contact], notes={"contact": [note]}))
		content = BeautifulSoup(
			frappe.db.get_value("FCRM Note", {"ghl_id": "note"}, "content"), "html.parser"
		)
		self.assertEqual((content.p.get_text(), content.b.get_text()), (words, "end"))
		self.assertEqual(content.find_all("script") + content.find_all(onerror=True), [])
