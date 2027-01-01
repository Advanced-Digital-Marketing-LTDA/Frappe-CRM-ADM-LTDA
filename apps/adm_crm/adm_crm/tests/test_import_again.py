"""What running the import again changes, and what its report counts, with a CRM kept in memory."""

import copy
import re
from collections import Counter

from frappe.tests import IntegrationTestCase
from hypothesis import given, settings
from hypothesis import strategies as st

from adm_crm.tests.gohighlevel import (
	CRM,
	OWNER,
	OWNER_EMAIL,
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


class TestReport(IntegrationTestCase):
	# What the report calls the records that were there before the run.
	KINDS = {
		"leads": "CRM Lead",
		"contacts": "Contact",
		"deals": "CRM Deal",
		"notes": "FCRM Note",
		"custom field notes": "FCRM Note",
	}

	def counts(self, report: str, part: str) -> Counter:
		"""How many records of each type a part of the report counts."""
		_, _, rest = report.partition(f"## {part}")
		counted = Counter()
		for what, count in re.findall(r"^- (.+): (\d+)$", rest.partition("\n## ")[0], re.MULTILINE):
			counted[self.KINDS.get(what, what)] += int(count)
		return counted

	# rule: R-report-1
	@unlimited
	@given(
		two_states(owners=st.just(OWNER)), st.booleans(), st.sampled_from([OWNER_EMAIL, "nobody@example.com"])
	)
	def test_the_report_counts_the_records_that_are_new_changed_and_as_they_were(self, states, update, owner):
		crm = CRM()
		for state in states:
			state.users[OWNER] = owner
			before = copy.deepcopy(crm.records)
			crm.created.clear()
			report = import_into(crm, state, update)
			text = report.render(crm.created)
			changed = Counter(key[0] for key, record in before.items() if crm.records[key] != record)
			moved = Counter(doctype for doctype, _ in before if doctype in self.KINDS.values())
			self.assertEqual(
				self.counts(text, "Created"),
				Counter(doctype for doctype, _ in crm.records.keys() - before.keys()),
			)
			self.assertEqual(self.counts(text, "Updated"), changed)
			self.assertEqual(self.counts(text, "Already"), moved - changed)
			# An owner the CRM does not know is listed by every run that fills records in.
			self.assertEqual(owner in text, owner != OWNER_EMAIL and (update or not moved))
