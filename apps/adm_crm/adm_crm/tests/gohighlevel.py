"""A made-up GoHighLevel location, the API that serves it, and a CRM kept in memory to import it into."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from hypothesis import strategies as st

from adm_crm.ghl_import import GHL, Importer, Rejected, Report
from adm_crm.tests.generators import emails, us_numbers
from adm_crm.tests.web import internet

LOCATION = "location"
OWNER = "user-1"
OWNER_EMAIL = "gohighlevel-owner@example.com"
FILES = "files.example.com"
TEXT_TYPES = (
	"TYPE_SMS",
	"TYPE_CAMPAIGN_SMS",
	"TYPE_CAMPAIGN_MANUAL_SMS",
	"TYPE_CUSTOM_SMS",
	"TYPE_CUSTOM_PROVIDER_SMS",
)
CALL_TYPES = (
	"TYPE_CALL",
	"TYPE_CAMPAIGN_CALL",
	"TYPE_CAMPAIGN_MANUAL_CALL",
	"TYPE_IVR_CALL",
	"TYPE_CUSTOM_CALL",
)
STAGES = ("stage-1", "stage-2")
CLOSED = ("won", "lost", "abandoned")
# GoHighLevel's status of a sent text or a call, and the CRM's.
SENT = {
	"delivered": "Delivered",
	"read": "Read",
	"sent": "Sent",
	"failed": "Failed",
	"undelivered": "Undelivered",
	"pending": "Queued",
	"queued": "Queued",
	"scheduled": "Scheduled",
	"opt_out": "Failed",
}
CALLED = {
	"completed": "Completed",
	"answered": "Completed",
	"busy": "Busy",
	"no-answer": "No Answer",
	"failed": "Failed",
	"canceled": "Canceled",
	"voicemail": "No Answer",
	"pending": "Initiated",
}

# Far more than an import of the largest generated location makes.
MOST_REQUESTS = 1000
maybe_owned = st.sampled_from([None, OWNER])
wild = st.text("aZ é'\"&<>/,-9", max_size=12)
# Names Frappe accepts for people and companies.
plain = st.builds("{}{}".format, st.text("aZ é'&,-9", max_size=10), st.sampled_from("aZé"))
moments = st.datetimes(datetime(2015, 1, 1), datetime(2026, 12, 1), timezones=st.just(UTC))


def maybe(values: st.SearchStrategy) -> st.SearchStrategy:
	return values | st.sampled_from([None, ""])


def ghl_time(moment: datetime) -> str:
	return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Location:
	contacts: list[dict]
	opportunities: list[dict] = field(default_factory=list)
	notes: dict[str, list[dict]] = field(default_factory=dict)
	texts: list[dict] = field(default_factory=list)
	calls: list[dict] = field(default_factory=list)
	custom_fields: dict[str, str] = field(
		default_factory=lambda: {"field-1": "Gate code", "field-2": "Pool <size>"}
	)
	users: dict[str, str] = field(default_factory=lambda: {OWNER: OWNER_EMAIL})
	files: dict[str, bytes] = field(default_factory=dict)
	refused: dict[str, int] = field(default_factory=dict)  # path -> the status it is refused with
	asked: list = field(default_factory=list)
	pipeline: str = "Sales"

	def deals_of(self, contact: dict) -> list[dict]:
		return [deal for deal in self.opportunities if deal["contactId"] == contact["id"]]

	def record_of(self, contact_id: str) -> tuple[str, str]:
		"""The CRM record that a contact's notes, texts and calls belong on."""
		deals = [deal for deal in self.opportunities if deal["contactId"] == contact_id]
		if not deals:
			return "CRM Lead", f"CRM Lead {contact_id}"
		return "CRM Deal", f"CRM Deal {max(deals, key=lambda deal: deal['updatedAt'])['id']}"

	def answer(self, request):
		self.asked.append(request)
		if len(self.asked) > MOST_REQUESTS:
			raise AssertionError("The import does not stop asking")
		if request.path in self.refused:
			return self.refused[request.path], {"message": "refused"}
		if request.host == FILES:
			return (200, self.files[request.url]) if request.url in self.files else (404, b"")
		return 200, self.data(request)

	def data(self, request) -> dict:
		match request.path.strip("/").split("/"):
			case ["opportunities", "pipelines"]:
				stages = [{"id": stage, "name": stage.title()} for stage in STAGES]
				return {"pipelines": [{"name": self.pipeline, "stages": stages}]}
			case ["locations", _, "customFields"]:
				return {
					"customFields": [{"id": key, "name": name} for key, name in self.custom_fields.items()]
				}
			case ["users", user]:
				return {"email": self.users.get(user)}
			case ["contacts", "search"]:
				start = (request.json["page"] - 1) * request.json["pageLimit"]
				return {
					"contacts": [
						{"id": c["id"]} for c in self.contacts[start : start + request.json["pageLimit"]]
					]
				}
			case ["contacts", contact_id, "notes"]:
				return {"notes": self.notes.get(contact_id, [])}
			case ["contacts", contact_id]:
				return {"contact": next(contact for contact in self.contacts if contact["id"] == contact_id)}
			case ["opportunities", "search"]:
				page, limit = int(request.query["page"]), int(request.query["limit"])
				if page < 1:
					raise ValueError("GoHighLevel counts pages from 1")
				more = page * limit < len(self.opportunities)
				return {
					"opportunities": self.opportunities[(page - 1) * limit : page * limit],
					"meta": {"nextPage": page + 1 if more else None},
				}
			case ["conversations", "messages", "export"]:
				messages = {"SMS": self.texts, "Call": self.calls}[request.query["channel"]]
				start, limit = int(request.query.get("cursor", 0)), int(request.query["limit"])
				after = start + limit
				return {
					"messages": messages[start:after],
					"nextCursor": str(after) if after < len(messages) else None,
				}


def contacts(contact_id: str, owners=maybe_owned, name=wild) -> st.SearchStrategy[dict]:
	return st.fixed_dictionaries(
		{
			"id": st.just(contact_id),
			"firstName": maybe(name),
			"lastName": maybe(name),
			"email": maybe(emails),
			"phone": maybe(us_numbers),
			"companyName": maybe(name),
			"website": maybe(st.just("example.com")),
			"source": maybe(name),
			"assignedTo": owners,
			"tags": st.lists(st.sampled_from(["pool", "vip", "spa"]), unique=True),
			"customFields": st.lists(
				st.fixed_dictionaries(
					{
						"id": st.sampled_from(["field-1", "field-2", "field-gone"]),
						"value": maybe(wild) | st.integers(),
					}
				),
				max_size=3,
				unique_by=lambda custom: custom["id"],
			),
		}
	)


def opportunities(
	deal_id: str, contact_id: str, rank: int, owners=maybe_owned, name=wild
) -> st.SearchStrategy[dict]:
	return st.fixed_dictionaries(
		{
			"id": st.just(deal_id),
			"contactId": st.just(contact_id),
			"name": maybe(name),
			"monetaryValue": st.none() | st.integers(0, 10**8).map(lambda cents: cents / 100),
			"status": st.sampled_from(["open", *CLOSED]),
			"pipelineStageId": st.sampled_from(STAGES),
			"assignedTo": owners,
			"updatedAt": st.just(f"2026-01-{rank:02}T00:00:00.000Z"),
		}
	)


def notes(note_id: str, body=wild) -> st.SearchStrategy[dict]:
	when = moments.map(ghl_time)
	return st.fixed_dictionaries(
		{"id": st.just(note_id), "title": maybe(plain), "body": maybe(body), "dateAdded": when}
	)


@st.composite
def locations_of_shape(draw, shape: list[int], **values) -> Location:
	"""A location with a contact for each number, with that many opportunities and a note."""
	total = sum(shape)
	ranks = iter(draw(st.permutations(range(1, total + 1))))
	location = Location([draw(contacts(f"contact-{number}", **values)) for number in range(len(shape))])
	for number, deals in enumerate(shape):
		contact_id = f"contact-{number}"
		for deal in range(deals):
			location.opportunities.append(
				draw(opportunities(f"deal-{number}-{deal}", contact_id, next(ranks), **values))
			)
		location.notes[contact_id] = [draw(notes(f"note-{number}", values.get("name", wild)))]
	return location


shapes = st.lists(st.integers(0, 2), min_size=1, max_size=3)


def locations(**values) -> st.SearchStrategy[Location]:
	return shapes.flatmap(lambda shape: locations_of_shape(shape, **values))


def two_states(**values) -> st.SearchStrategy[tuple[Location, Location]]:
	"""One location at two times: the same people and deals with other values."""
	return shapes.flatmap(
		lambda shape: st.tuples(locations_of_shape(shape, **values), locations_of_shape(shape, **values))
	)


@st.composite
def messages(draw, message_id: str, contact_id: str, types: tuple[str, ...], **values) -> dict:
	return {
		"id": message_id,
		"contactId": contact_id,
		"messageType": draw(st.sampled_from(types)),
		"direction": draw(st.sampled_from(["inbound", "outbound"])),
		"dateAdded": ghl_time(draw(moments)),
		**{key: draw(value) for key, value in values.items()},
	}


lengths = st.none() | st.integers(0, 7200)


def calls(call_id: str, contact_id: str):
	meta = st.fixed_dictionaries(
		{"callStatus": st.sampled_from([*CALLED, None, "teleported"]), "callDuration": lengths}
	)
	return messages(call_id, contact_id, CALL_TYPES, meta=meta)


def texts(text_id: str, contact_id: str, pictures: int = 3):
	names = st.lists(st.sampled_from(["image.jpg", "a%20b.png", "clip.mp4"]), max_size=pictures)
	urls = names.map(
		lambda files: [f"https://{FILES}/{text_id}/{n}/{name}?token=1" for n, name in enumerate(files)]
	)
	status = st.sampled_from([*SENT, None, "teleported"])
	return messages(
		text_id, contact_id, TEXT_TYPES, body=maybe(wild), status=status, attachments=st.none() | urls
	)


class CRM:
	"""Keeps records as the import's writer. Names come from what identifies a record in GoHighLevel, and a second
	record with the same name is an error, so nothing is moved twice unnoticed."""

	dry_run = False

	def __init__(self, refuses=lambda doctype, doc: False):
		self.records = {("User", OWNER_EMAIL): {"name": OWNER_EMAIL}}
		self.tags = {}
		self.created = Counter()
		self.refuses = refuses

	def of(self, doctype: str) -> dict[str, dict]:
		return {name: doc for (kind, name), doc in self.records.items() if kind == doctype}

	def find(self, doctype: str, filters: dict) -> str | None:
		found = (
			name for name, doc in self.of(doctype).items() if filters.items() <= {"name": name, **doc}.items()
		)
		return next(found, None)

	def insert(self, doctype: str, doc: dict, name: str | None = None) -> str:
		if self.refuses(doctype, doc):
			raise Rejected(f"{doctype} is not accepted")
		own_id = (
			doc.get("ghl_id")
			or doc.get("external_id")
			or f"{doc.get('title')} on {doc.get('reference_docname')}"
		)
		name = name or doc.get("id") or f"{doctype} {own_id}"
		assert (doctype, name) not in self.records, f"{doctype} {name} was moved twice"
		self.records[doctype, name] = dict(doc)
		self.created[doctype] += 1
		return name

	def update(self, doctype: str, name: str, values: dict) -> bool:
		record = self.records[doctype, name]
		if self.refuses(doctype, {**record, **values}):
			raise Rejected(f"{doctype} is not accepted")
		changed = any(record.get(key) != value for key, value in values.items())
		record.update(values)
		return changed

	def ensure(self, doctype: str, name: str, doc: dict) -> None:
		if (doctype, name) not in self.records:
			self.insert(doctype, doc, name)

	def attach(self, doctype: str, name: str, file_name: str, content: bytes) -> None:
		doc = {
			"attached_to_doctype": doctype,
			"attached_to_name": name,
			"file_name": file_name,
			"content": content,
		}
		self.insert("File", doc, f"{name}/{file_name}")

	def add_tag(self, doctype: str, name: str, tag: str) -> None:
		if self.refuses("Tag", {"tag": tag}):
			raise Rejected("Tag is not accepted")
		self.tags.setdefault(name, set()).add(tag)


def import_into(
	crm,
	location: Location,
	update: bool = False,
	timezone: str = "America/Chicago",
	number: str = "+18325550100",
) -> Report:
	report = Report("Test", update)
	with internet(location.answer):
		Importer(GHL("token", LOCATION), crm, report, ZoneInfo(timezone), number).run()
	return report
