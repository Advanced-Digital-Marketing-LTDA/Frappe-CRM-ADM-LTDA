"""What the import does with what cannot move, with a CRM kept in memory."""

import requests
from frappe.tests import IntegrationTestCase
from hypothesis import given, settings
from hypothesis import strategies as st

from adm_crm.tests.gohighlevel import (
	CRM,
	OWNER,
	Location,
	import_into,
	locations,
	texts,
)

unlimited = settings(deadline=None)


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
