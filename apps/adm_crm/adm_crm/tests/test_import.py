"""What the import moves, from the API's answers to the records, with a CRM kept in memory."""

import copy
from datetime import datetime
from zoneinfo import ZoneInfo, available_timezones

import requests
from bs4 import BeautifulSoup
from frappe.tests import IntegrationTestCase
from hypothesis import given, settings
from hypothesis import strategies as st

from adm_crm.tests.generators import us_numbers
from adm_crm.tests.gohighlevel import (
	CALLED,
	CRM,
	FILES,
	OWNER,
	OWNER_EMAIL,
	SENT,
	Location,
	calls,
	contacts,
	import_into,
	locations,
	opportunities,
	texts,
	two_states,
)

unlimited = settings(deadline=None)

# The longest name the CRM gives a deal status.
STATUS_LENGTH = 140


class TestRecords(IntegrationTestCase):
	# rule: R-import-1
	@unlimited
	@given(locations())
	def test_a_contact_becomes_a_lead_or_with_opportunities_a_contact_with_deals(self, location):
		crm = CRM()
		import_into(crm, location)
		alone = [contact for contact in location.contacts if not location.deals_of(contact)]
		self.assertEqual(
			{doc["ghl_id"] for doc in crm.of("CRM Lead").values()}, {contact["id"] for contact in alone}
		)
		for contact in location.contacts:
			company = (contact["companyName"] or "").strip()
			source = (contact["source"] or "").strip() or None
			if contact in alone:
				lead = crm.records["CRM Lead", f"CRM Lead {contact['id']}"]
				self.assertEqual((lead["last_name"], lead["email"]), (contact["lastName"], contact["email"]))
				self.assertEqual(
					(lead["mobile_no"], lead["organization"]), (contact["phone"], contact["companyName"])
				)
				self.assertEqual((lead["website"], lead["source"]), (contact["website"], source))
			else:
				person = crm.records["Contact", f"Contact {contact['id']}"]
				self.assertEqual(
					(person["last_name"], person["company_name"]),
					(contact["lastName"], contact["companyName"]),
				)
				self.assertEqual(
					[row["email_id"] for row in person["email_ids"]],
					[contact["email"]] if contact["email"] else [],
				)
				self.assertEqual(
					[row["phone"] for row in person["phone_nos"]],
					[contact["phone"]] if contact["phone"] else [],
				)
			for opportunity in location.deals_of(contact):
				deal = crm.records["CRM Deal", f"CRM Deal {opportunity['id']}"]
				self.assertEqual(deal["contacts"], [{"contact": f"Contact {contact['id']}", "is_primary": 1}])
				self.assertEqual((deal["organization"], deal["source"]), (company or None, source))
				self.assertEqual(deal["deal_value"], opportunity["monetaryValue"] or 0)
				self.assertTrue(not company or company in crm.of("CRM Organization"))
			self.assertTrue(not source or source in crm.of("CRM Lead Source"))
		self.assertEqual(len(crm.of("CRM Deal")), len(location.opportunities))

	# rule: R-import-2
	@unlimited
	@given(contacts("contact"), st.booleans())
	def test_a_person_without_a_name_is_named_by_phone_then_email(self, contact, deal):
		location = Location(
			[contact], [{"id": "deal", "contactId": "contact", "status": "won"}] if deal else []
		)
		crm = CRM()
		import_into(crm, location)
		known = [contact[key] for key in ("firstName", "phone", "email") if contact[key]]
		record = crm.records[("Contact", "Contact contact") if deal else ("CRM Lead", "CRM Lead contact")]
		self.assertEqual(record["first_name"], known[0] if known else "GoHighLevel contact")

	# rule: R-import-3
	@unlimited
	@given(locations(), st.integers(1, STATUS_LENGTH + 20))
	def test_a_deal_keeps_its_stage_until_it_is_won_or_lost(self, location, length):
		location.pipeline = "a" * length
		crm = CRM()
		import_into(crm, location)
		for opportunity in location.opportunities:
			deal = crm.records["CRM Deal", f"CRM Deal {opportunity['id']}"]
			if opportunity["status"] == "open":
				stage = f"{location.pipeline}: {opportunity['pipelineStageId'].title()}"
				self.assertTrue(stage.startswith(deal["status"]))
				self.assertEqual(len(deal["status"]), min(len(stage), STATUS_LENGTH))
				self.assertIn(deal["status"], crm.of("CRM Deal Status"))
			else:
				self.assertEqual(deal["status"], "Won" if opportunity["status"] == "won" else "Lost")
			lost = deal["status"] == "Lost"
			self.assertEqual(
				(bool(deal["lost_reason"]), opportunity["status"] in (deal["lost_notes"] or "")), (lost, lost)
			)
		stages = list(crm.of("CRM Deal Status").values())
		positions = [stage["position"] for stage in stages]
		self.assertEqual(positions, sorted(set(positions)))
		self.assertEqual([stage["type"] for stage in stages], ["Open", *["Ongoing"] * (len(stages) - 1)])

	# rule: R-import-4
	@unlimited
	@given(locations(), st.sampled_from([None, OWNER_EMAIL, "nobody@example.com"]), st.none() | st.just(404))
	def test_a_record_belongs_to_the_crm_user_with_the_owners_email(self, location, email, refused):
		location.users[OWNER] = email
		if refused:
			location.refused[f"/users/{OWNER}"] = refused
		crm = CRM()
		report = import_into(crm, location)
		found = email if email == OWNER_EMAIL and not refused else None
		people = {contact["id"]: contact["assignedTo"] for contact in location.contacts}
		for contact_id in people.keys() - {deal["contactId"] for deal in location.opportunities}:
			owner = crm.records["CRM Lead", f"CRM Lead {contact_id}"]["lead_owner"]
			self.assertEqual(owner, found if people[contact_id] else None)
		for deal in location.opportunities:
			owner = crm.records["CRM Deal", f"CRM Deal {deal['id']}"]["deal_owner"]
			self.assertEqual(owner, found if deal["assignedTo"] or people[deal["contactId"]] else None)
		used = any(people.values()) or any(deal["assignedTo"] for deal in location.opportunities)
		named = [note for note in report.notes if (OWNER if refused else email or OWNER) in note]
		self.assertEqual(len(named), int(bool(used and not found and (refused or email))))

	# rule: R-import-5
	@unlimited
	@given(locations())
	def test_tags_and_custom_fields_go_on_the_lead_and_on_each_deal(self, location):
		crm = CRM()
		import_into(crm, location)
		for contact in location.contacts:
			deals = location.deals_of(contact)
			records = {f"CRM Deal {deal['id']}": deal["name"] for deal in deals} or {
				f"CRM Lead {contact['id']}": None
			}
			filled = [custom for custom in contact["customFields"] if custom["value"] not in (None, "")]
			for name, title in records.items():
				self.assertEqual(crm.tags.get(name, set()), set(contact["tags"]))
				shown = [
					(location.custom_fields.get(custom["id"], custom["id"]), str(custom["value"]))
					for custom in filled
				]
				shown += [("Opportunity name", title)] if title else []
				note = crm.of("FCRM Note").get(
					f"FCRM Note GoHighLevel custom fields on {name}", {"content": ""}
				)
				# Read as a browser does: what looks like HTML in a value is still its text.
				lines = [
					line.get_text() for line in BeautifulSoup(note["content"], "html.parser").find_all("li")
				]
				self.assertCountEqual(lines, [f"{label}: {value}" for label, value in shown])

	# rule: R-import-6
	@unlimited
	@given(locations())
	def test_notes_go_on_the_lead_or_the_latest_deal(self, location):
		crm = CRM()
		import_into(crm, location)
		for contact_id, notes in location.notes.items():
			for note in notes:
				saved = crm.records["FCRM Note", f"FCRM Note {note['id']}"]
				self.assertEqual(
					(saved["reference_doctype"], saved["reference_docname"]), location.record_of(contact_id)
				)
				self.assertEqual(saved["content"], note["body"] or "")
				self.assertIn(note["title"] or note["dateAdded"][:10], saved["title"])

	# rule: R-import-7
	@unlimited
	@given(
		contacts("contact"),
		st.none() | st.booleans(),
		st.sampled_from([None, {}, {"status": "active"}, {"status": "inactive"}]),
	)
	def test_only_people_who_opted_out_of_texts_are_opted_out(self, contact, dnd, sms):
		crm = CRM()
		import_into(crm, Location([{**contact, "dnd": dnd, "dndSettings": {"SMS": sms}}]))
		opted_out = bool(contact["phone"] and (dnd or sms == {"status": "active"}))
		self.assertEqual(set(crm.of("SMS Opt Out")), {contact["phone"]} if opted_out else set())


class TestMessages(IntegrationTestCase):
	def location(self, contact, deals, texts=(), calls=()) -> Location:
		location = Location([contact, {"id": "other"}], list(deals), texts=list(texts), calls=list(calls))
		for text in texts:
			location.files |= {url: url.encode() for url in text["attachments"] or []}
		return location

	deals = st.lists(st.integers(1, 28), max_size=3, unique=True).flatmap(
		lambda ranks: st.tuples(*(opportunities(f"deal-{rank}", "contact", rank) for rank in ranks))
	)

	# rule: R-import-8
	@unlimited
	@given(
		contacts("contact"),
		deals,
		texts("text", "contact"),
		us_numbers,
		st.sampled_from(sorted(available_timezones())),
	)
	def test_a_text_goes_on_the_record_of_its_contact(self, contact, deals, text, business, timezone):
		location, crm = self.location(contact, deals, [text]), CRM()
		report = import_into(crm, location, timezone=timezone, number=business)
		saved = crm.records["SMS Message", "SMS Message text"]
		self.assertEqual((saved["reference_doctype"], saved["reference_name"]), location.record_of("contact"))
		incoming = text["direction"] == "inbound"
		sides = (contact["phone"], business) if incoming else (business, contact["phone"])
		self.assertEqual(
			(saved["direction"], saved["from_number"], saved["to_number"]),
			("Incoming" if incoming else "Outgoing", *sides),
		)
		self.assertEqual((saved["body"], saved["num_media"]), (text["body"], len(text["attachments"] or [])))
		self.assertEqual(saved["status"], "Received" if incoming else SENT.get(text["status"], "Sent"))
		self.assertEqual(
			any("Text text" in note for note in report.notes), not incoming and text["status"] not in SENT
		)
		self.assert_same_moment(saved["sent_on"], text["dateAdded"], timezone)
		files = {file["content"].decode() for file in crm.of("File").values()}
		self.assertEqual(files, set(text["attachments"] or []))
		self.assertEqual(
			{file["attached_to_name"] for file in crm.of("File").values()},
			{"SMS Message text"} if files else set(),
		)

	# rule: R-import-9
	@unlimited
	@given(
		contacts("contact"),
		deals,
		calls("call", "contact"),
		us_numbers,
		st.sampled_from(sorted(available_timezones())),
	)
	def test_a_call_goes_on_the_record_of_its_contact(self, contact, deals, call, business, timezone):
		location, crm = self.location(contact, deals, calls=[call]), CRM()
		report = import_into(crm, location, timezone=timezone, number=business)
		saved = crm.records["CRM Call Log", "ghl-call"]
		self.assertEqual(
			(saved["reference_doctype"], saved["reference_docname"]), location.record_of("contact")
		)
		incoming = call["direction"] == "inbound"
		sides = (contact["phone"], business) if incoming else (business, contact["phone"])
		self.assertEqual(
			(saved["type"], saved["from"], saved["to"]), ("Incoming" if incoming else "Outgoing", *sides)
		)
		status, length = call["meta"]["callStatus"], call["meta"]["callDuration"]
		self.assertEqual((saved["status"], saved["duration"]), (CALLED.get(status, "Completed"), length or 0))
		listed = [note for note in report.notes if "Call call" in note]
		self.assertEqual(len(listed), (status not in CALLED) + (length is None))
		self.assertEqual(any("teleported" in note for note in listed), status == "teleported")
		self.assert_same_moment(saved["start_time"], call["dateAdded"], timezone)

	def assert_same_moment(self, saved: str, sent: str, timezone: str) -> None:
		"""The site's clock time is the moment GoHighLevel gave in UTC, to the second."""
		local = datetime.fromisoformat(saved)
		moment = datetime.fromisoformat(sent).replace(microsecond=0)
		# When clocks go back, an hour comes twice.
		self.assertIn(moment, [local.replace(tzinfo=ZoneInfo(timezone), fold=fold) for fold in (0, 1)])

	# rule: R-import-10
	@unlimited
	@given(
		contacts("contact"),
		texts("text", "contact"),
		st.sampled_from(["TYPE_EMAIL", "TYPE_FACEBOOK", "TYPE_LIVE_CHAT", None]),
	)
	def test_other_kinds_of_messages_are_not_moved(self, contact, text, kind):
		crm, other = CRM(), {**text, "messageType": kind}
		import_into(crm, self.location(contact, [], [other], [{**other, "meta": {}}]))
		self.assertEqual({**crm.of("SMS Message"), **crm.of("CRM Call Log")}, {})

	# rule: R-import-11
	@unlimited
	@given(
		st.lists(texts("text", "contact").map(lambda text: text["direction"]), max_size=4),
		st.integers(0, 4),
		st.booleans(),
	)
	def test_messages_of_a_contact_that_was_not_moved_are_counted(self, directions, calls, deleted):
		message = {"contactId": "contact", "dateAdded": "2026-01-31T20:05:09.123Z"}
		sent = [
			{**message, "id": f"text-{n}", "messageType": "TYPE_SMS", "direction": d}
			for n, d in enumerate(directions)
		]
		called = [{**message, "id": f"call-{n}", "messageType": "TYPE_CALL"} for n in range(calls)]
		location = self.location({"id": "contact"}, [], texts=[], calls=called)
		location.texts = sent
		if deleted:
			location.refused["/contacts/contact"] = 404
		crm = CRM(refuses=lambda doctype, doc: doctype == "CRM Lead" and doc["ghl_id"] == "contact")
		report = import_into(crm, location)
		self.assertEqual({**crm.of("SMS Message"), **crm.of("CRM Call Log")}, {})
		left = [note for note in report.notes if "Texts and calls" in note]
		self.assertEqual([f" {len(sent) + calls}." in note for note in left], [True] if sent or calls else [])

	# rule: R-import-12
	@unlimited
	@given(
		texts("text", "contact", pictures=4),
		st.lists(st.booleans(), min_size=4, max_size=4),
		st.sampled_from([403, 404, 410]),
	)
	def test_a_picture_that_is_gone_is_listed_and_moved_once_it_is_back(self, text, gone, status):
		location, crm = self.location({"id": "contact"}, [], [text]), CRM()
		pictures = text["attachments"] or []
		location.refused = {
			url.partition(FILES)[2].partition("?")[0]: status
			for url, lost in zip(pictures, gone, strict=False)
			if lost
		}
		report = import_into(crm, location)
		self.assertEqual(len(crm.of("File")), len(pictures) - len(location.refused))
		listed = [note for note in report.notes if "Picture" in note]
		lost = [number for number, (_, gone) in enumerate(zip(pictures, gone, strict=False), 1) if gone]
		self.assertEqual(
			[f"Picture {n} " in note and str(status) in note for n, note in zip(lost, listed, strict=True)],
			[True] * len(lost),
		)
		location.refused = {}
		import_into(crm, location)
		self.assertCountEqual([file["content"].decode() for file in crm.of("File").values()], pictures)


class TestRunningAgain(IntegrationTestCase):
	# rule: R-again-1
	@unlimited
	@given(locations(), texts("text", "contact-0"), calls("call", "contact-0"), st.booleans())
	def test_running_again_adds_and_changes_nothing(self, location, text, call, update):
		location.texts, location.calls = [text], [call]
		location.files = {url: url.encode() for url in text["attachments"] or []}
		crm = CRM()
		import_into(crm, location)
		before, created = copy.deepcopy((crm.records, crm.tags)), crm.created.copy()
		report = import_into(crm, location, update)
		self.assertEqual((crm.records, crm.tags), before)
		self.assertEqual((crm.created, report.updated.total()), (created, 0))
		moved = len(location.contacts) + len(location.opportunities) + len(location.notes) + 2
		notes = sum(name.startswith("FCRM Note GoHighLevel custom fields") for name in crm.of("FCRM Note"))
		self.assertEqual(report.skipped.total(), moved + notes)

	# rule: R-again-2
	@unlimited
	@given(two_states())
	def test_an_update_gives_what_a_first_import_would(self, states):
		before, after = states
		crm, fresh = CRM(), CRM()
		import_into(crm, before)
		report = import_into(crm, after, update=True)
		import_into(fresh, after)
		for (doctype, name), record in fresh.records.items():
			updated = crm.records[doctype, name]
			# A note stays on the record it was made on.
			placed = ("reference_doctype", "reference_docname") if doctype == "FCRM Note" else ()
			self.assertEqual(
				{k: v for k, v in updated.items() if k not in placed},
				{k: v for k, v in record.items() if k not in placed},
			)
		emptied = [
			doc["content"] for name, doc in crm.of("FCRM Note").items() if name not in fresh.of("FCRM Note")
		]
		self.assertEqual(set(emptied) - {""}, set())
		self.assertEqual(report.updated.total() > 0, self.differs(before, after))

	def differs(self, before: Location, after: Location) -> bool:
		"""Whether a first import of each gives other records, apart from tags and where notes are."""
		old, new = CRM(), CRM()
		import_into(old, before)
		import_into(new, after)
		shown = ("CRM Lead", "Contact", "CRM Deal", "FCRM Note")

		def values(crm: CRM, key: tuple[str, str]) -> dict:
			return {k: v for k, v in crm.records.get(key, {}).items() if "reference" not in k}

		return any(values(old, key) != values(new, key) for key in old.records if key[0] in shown)

	# rule: R-again-3
	@unlimited
	@given(two_states())
	def test_without_the_option_existing_records_keep_their_values(self, states):
		crm = CRM()
		import_into(crm, states[0])
		kept = copy.deepcopy(crm.records)
		report = import_into(crm, states[1])
		self.assertEqual({key: crm.records[key] for key in kept}, kept)
		self.assertEqual(report.updated.total(), 0)

	# rule: R-again-4
	@unlimited
	@given(two_states(owners=st.just(OWNER)), st.sampled_from([None, "nobody@example.com"]))
	def test_an_owner_without_a_crm_user_leaves_the_owner_as_it_is(self, states, email):
		crm = CRM()
		import_into(crm, states[0])
		states[1].users[OWNER] = email
		import_into(crm, states[1], update=True)
		owners = [doc["lead_owner"] for doc in crm.of("CRM Lead").values()] + [
			doc["deal_owner"] for doc in crm.of("CRM Deal").values()
		]
		self.assertEqual(set(owners), {OWNER_EMAIL})

	# rule: R-again-5
	@unlimited
	@given(contacts("contact"), opportunities("deal", "contact", 1), st.booleans())
	def test_a_lead_that_became_a_deal_is_listed(self, contact, opportunity, update):
		crm = CRM()
		import_into(crm, Location([contact]))
		report = import_into(crm, Location([contact], [opportunity]), update)
		[listed] = [note for note in report.notes if "CRM Lead contact" in note]
		self.assertIn("Contact contact", listed)
		self.assertEqual((len(crm.of("CRM Lead")), len(crm.of("CRM Deal"))), (1, 1))


class TestWhatCannotMove(IntegrationTestCase):
	# rule: R-refused-1
	@unlimited
	@given(locations(), st.data())
	def test_a_refused_record_is_listed_and_the_rest_moves(self, location, data):
		whole = CRM()
		import_into(whole, location)
		movable = ("CRM Lead", "Contact", "CRM Deal", "FCRM Note")
		doctype, name = data.draw(st.sampled_from([key for key in whole.records if key[0] in movable]))
		refused = whole.records[doctype, name]
		identity = ("ghl_id", "title", "reference_docname")
		crm = CRM(
			refuses=lambda kind, doc: (
				kind == doctype and all(doc.get(key) == refused.get(key) for key in identity)
			)
		)
		report = import_into(crm, location)
		self.assertNotIn((doctype, name), crm.records)
		[listed] = [note for note in report.notes if note.startswith("Not moved: ")]
		latest = {location.record_of(contact["id"])[1] for contact in location.contacts}
		self.assertEqual(
			"notes, texts and calls" in listed, doctype in ("CRM Lead", "Contact") or name in latest
		)
		lost = whole.records.keys() - crm.records.keys()
		self.assertTrue(all(self.depends(whole, key, (doctype, name)) for key in lost), lost)

	def depends(self, crm: CRM, key: tuple[str, str], refused: tuple[str, str]) -> bool:
		"""Whether a record is the refused one, or belongs to it."""
		if key == refused or key[0] in ("CRM Organization", "CRM Lead Source", "CRM Deal Status"):
			return True
		doc = crm.records[key]
		parents = [("Contact", row["contact"]) for row in doc.get("contacts") or []]
		parents += (
			[(doc["reference_doctype"], doc["reference_docname"])] if doc.get("reference_docname") else []
		)
		return any(self.depends(crm, parent, refused) for parent in parents)

	# rule: R-refused-2
	@unlimited
	@given(locations(), st.data(), st.sampled_from([400, 404, 422]))
	def test_a_contact_deleted_during_the_run_is_listed_and_the_rest_moves(self, location, data, status):
		gone = data.draw(st.sampled_from(location.contacts))
		location.refused = {f"/contacts/{gone['id']}": status}
		crm, rest = CRM(), CRM()
		report = import_into(crm, location)
		self.assertEqual(
			[gone["id"] in note and str(status) in note for note in report.notes if "Not moved" in note],
			[True],
		)
		location.contacts.remove(gone)
		import_into(rest, location)
		self.assertEqual(crm.records, rest.records)

	# rule: R-refused-3
	@unlimited
	@given(locations(), st.sampled_from(["pool", "vip", "spa"]))
	def test_a_refused_tag_is_listed_and_the_rest_moves(self, location, tag):
		whole, crm = CRM(), CRM(refuses=lambda doctype, doc: doctype == "Tag" and doc["tag"] == tag)
		import_into(whole, location)
		report = import_into(crm, location)
		self.assertEqual(crm.records, whole.records)
		self.assertEqual(crm.tags, {name: tags - {tag} for name, tags in whole.tags.items() if tags - {tag}})
		listed = [note for note in report.notes if f"Tag {tag} " in note]
		self.assertEqual(len(listed), sum(tag in tags for tags in whole.tags.values()))

	# rule: R-refused-6
	@unlimited
	@given(texts("text", "contact", pictures=4), st.data())
	def test_a_refused_picture_is_listed_and_the_rest_moves(self, text, data):
		pictures = text["attachments"] or []
		refused = data.draw(st.sets(st.sampled_from(pictures))) if pictures else set()
		location = Location([{"id": "contact"}], texts=[text], files={url: url.encode() for url in pictures})
		crm = CRM(refuses=lambda doctype, doc: doctype == "File" and doc["content"].decode() in refused)
		report = import_into(crm, location)
		self.assertIn("SMS Message text", crm.of("SMS Message"))
		moved = [file["content"].decode() for file in crm.of("File").values()]
		self.assertCountEqual(moved, [url for url in pictures if url not in refused])
		listed = [note for note in report.notes if "Picture " in note]
		self.assertEqual(len(listed), len(refused))

	# rule: R-refused-4
	@unlimited
	@given(locations(), st.data())
	def test_a_deal_in_an_unlisted_stage_is_listed_and_the_rest_moves(self, location, data):
		deals = [deal for deal in location.opportunities if deal["status"] == "open"]
		lost = data.draw(st.lists(st.sampled_from(deals), unique_by=lambda deal: deal["id"])) if deals else []
		for deal in lost:
			deal["pipelineStageId"] = "stage-gone"
		crm = CRM()
		report = import_into(crm, location)
		moved = {doc["ghl_id"] for doc in crm.of("CRM Deal").values()}
		self.assertEqual(moved, {deal["id"] for deal in location.opportunities if deal not in lost})
		self.assertCountEqual(
			[note.split()[3] for note in report.notes if "stage-gone" in note], [deal["id"] for deal in lost]
		)

	# rule: R-refused-5
	@unlimited
	@given(
		locations(owners=st.just(OWNER)),
		st.sampled_from(
			[
				"/contacts/search",
				"/opportunities/search",
				"/conversations/messages/export",
				"/opportunities/pipelines",
			]
		)
		| st.just("/users/user-1"),
		st.sampled_from([401, 403, 500, 503]),
	)
	def test_a_refused_token_or_a_service_that_does_not_answer_stops_the_run(self, location, path, status):
		location.refused = {path: status}
		with self.assertRaises(requests.HTTPError):
			import_into(CRM(), location)

	# rule: R-refused-5
	@unlimited
	@given(
		locations(),
		st.sampled_from(["/contacts/search", "/opportunities/search", "/conversations/messages/export"]),
	)
	def test_a_refused_list_stops_the_run(self, location, path):
		location.refused = {path: 400}
		with self.assertRaises(requests.HTTPError):
			import_into(CRM(), location)


class TestReport(IntegrationTestCase):
	def section(self, report: str, title: str) -> list[str]:
		"""The lines of a part of the report."""
		_, _, rest = report.partition(f"## {title}")
		return [
			line.removeprefix("- ")
			for line in rest.partition("\n## ")[0].splitlines()[1:]
			if line.startswith("- ")
		]

	# rule: R-report-1
	@unlimited
	@given(two_states(), st.booleans())
	def test_the_report_counts_what_was_created_updated_and_skipped(self, states, update):
		crm = CRM()
		first = import_into(crm, states[0]).render(crm.created)
		self.assertEqual(self.section(first, "Created in Frappe CRM"), self.counted(crm.created))
		self.assertEqual(self.section(first, "Already in Frappe CRM"), ["nothing"])
		crm.created.clear()
		again = import_into(crm, states[1], update)
		text = again.render(crm.created)
		self.assertEqual(self.section(text, "Already in Frappe CRM"), self.counted(again.skipped))
		self.assertEqual(
			self.section(text, "Updated in Frappe CRM"), self.counted(again.updated) if update else []
		)
		self.assertEqual(self.section(text, "Needs a look"), again.notes)

	def counted(self, counts) -> list[str]:
		return [f"{what}: {count}" for what, count in sorted(counts.items())] or ["nothing"]
