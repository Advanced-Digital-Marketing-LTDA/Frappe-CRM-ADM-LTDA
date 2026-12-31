from collections import Counter
from contextlib import contextmanager
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.desk.doctype.tag.tag import DocTags
from frappe.model.document import Document
from frappe.utils import cast, cstr, get_datetime_str, get_system_timezone, now_datetime, strip_html
from frappe.utils.background_jobs import get_queue, is_job_enqueued
from PIL import UnidentifiedImageError
from rq.registry import StartedJobRegistry

from adm_crm.ghl_import import GHL, REJECTED_STATUSES, Importer, Rejected, Report
from adm_crm.phone import to_e164

DOCTYPE = "GoHighLevel Import"
LOG = "GoHighLevel Import Log"
JOB_ID = "gohighlevel_import"
QUEUE = "long"
# GoHighLevel is read one contact at a time, so a large location takes hours.
JOB_TIMEOUT = 24 * 60 * 60


class GoHighLevelImport(Document):
	def onload(self):
		self.set_onload("active", self.is_active())

	def validate(self):
		self.token = self.token.strip()
		self.location_id = self.location_id.strip()
		self.business_number = to_e164(self.business_number)

	def is_active(self) -> bool:
		"""Whether a run is waiting or working. A run stopped by a redeploy keeps its status, but its job stops
		reporting to the queue."""
		if self.status not in ("Queued", "Running"):
			return False
		# Marks jobs that stopped reporting as failed. Workers do this too, but only every ten minutes.
		StartedJobRegistry(queue=get_queue(QUEUE)).cleanup()
		return is_job_enqueued(JOB_ID)


def log(run: str, action: str, details: str | None = None, **record) -> None:
	"""Adds a line to the run's log. It is committed with the write it describes."""
	frappe.new_doc(LOG, run=run, action=action, details=details, **record).insert(ignore_permissions=True)


class LoggedReport(Report):
	"""Also logs what could not be moved. A dry run only reports it."""

	def __init__(self, business: str, update: bool, run: str | None):
		super().__init__(business, update)
		self.run = run

	def not_moved(self, message: str) -> None:
		super().not_moved(message)
		if self.run:
			log(self.run, "Error", message)
			frappe.db.commit()


# In a contact's tables of emails and phone numbers and a deal's table of contacts: the column that holds the
# value, and those that mark it.
TABLE_COLUMNS = {
	"contacts": ("contact", {"is_primary": "primary"}),
	"email_ids": ("email_id", {"is_primary": "primary"}),
	"phone_nos": ("phone", {"is_primary_mobile_no": "primary mobile", "is_primary_phone": "primary phone"}),
}


def as_text(doc: Document, fieldname: str) -> str:
	value = doc.get(fieldname)
	if fieldname in TABLE_COLUMNS:
		column, marks = TABLE_COLUMNS[fieldname]
		return "; ".join(", ".join([cstr(row.get(column)), *(marks[m] for m in marks if row.get(m))]) for row in value)
	return cstr(cast(doc.meta.get_field(fieldname).fieldtype, value)).strip()


class SiteRecords:
	"""Writes the import's records into this site. Each write is committed, so a run that stops keeps what it
	moved and the next one skips it. Only System Managers can start an import, so permissions are not checked."""

	def __init__(self, dry_run: bool, run: str):
		self.dry_run = dry_run
		self.run = run
		self.created = Counter()
		self.inserting = None  # the record being written, named in the error of a run it stops

	def find(self, doctype: str, filters: dict) -> str | None:
		return frappe.db.get_value(doctype, filters)

	def insert(self, doctype: str, doc: dict) -> str:
		if self.dry_run:
			self.created[doctype] += 1
			return f"(new {doctype})"
		ghl_id = doc.get("ghl_id") or doc.get("external_id")
		self.inserting = f"{doctype} (GoHighLevel ID {ghl_id})" if ghl_id else doctype
		with self.writing():
			name = frappe.new_doc(doctype, **doc).insert(ignore_permissions=True).name
			log(self.run, "Created", record_type=doctype, record=name, ghl_id=ghl_id)
		self.inserting = None
		self.created[doctype] += 1
		return name

	def update(self, doctype: str, name: str, values: dict) -> bool:
		"""Gives a record these values, whatever it holds now, and returns whether that changed it."""
		doc = frappe.get_doc(doctype, name)
		wanted = frappe.get_doc(doctype, name).update(values)
		wanted._sanitize_content()  # as saving does, so formatted text compares equal to what was saved
		changes = {f: (as_text(doc, f), as_text(wanted, f)) for f in values if as_text(doc, f) != as_text(wanted, f)}
		if not changes:
			return False
		if self.dry_run:
			return True
		self.inserting = f"{doctype} {name}"
		with self.writing():
			doc.update({f: values[f] for f in changes}).save(ignore_permissions=True)
			details = "\n".join(f"{doc.meta.get_label(f)}: {old!r} -> {new!r}" for f, (old, new) in changes.items())
			log(self.run, "Updated", details, record_type=doctype, record=name, ghl_id=doc.ghl_id)
		self.inserting = None
		return True

	def ensure(self, doctype: str, name: str, doc: dict) -> None:
		if self.dry_run or frappe.db.exists(doctype, name):
			return
		self.insert(doctype, doc)

	def attach(self, doctype: str, name: str, file_name: str, content: bytes) -> None:
		self.insert(
			"File",
			{
				"file_name": file_name,
				"attached_to_doctype": doctype,
				"attached_to_name": name,
				"folder": "Home",
				"is_private": 1,
				"content": content,
			},
		)

	def add_tag(self, doctype: str, name: str, tag: str) -> None:
		if self.dry_run:
			return
		tags = DocTags(doctype)
		with self.writing():
			before = tags.get_tags(name)
			tags.add(name, tag)
			if tags.get_tags(name) != before:
				log(self.run, "Updated", f"Tag added: {tag}", record_type=doctype, record=name)

	@contextmanager
	def writing(self):
		"""Commits a write, or undoes it and raises Rejected if the site does not accept the record."""
		try:
			yield
		except (frappe.ValidationError, frappe.NameError) as error:
			# Others of these classes, such as a site in maintenance, are no fault of the record.
			if error.http_status_code not in REJECTED_STATUSES:
				raise
			self.undo()
			raise Rejected(" ".join(strip_html(str(error)).split())) from error
		except UnidentifiedImageError as error:
			self.undo()
			raise Rejected("Frappe CRM cannot open this picture") from error
		frappe.db.commit()

	def undo(self) -> None:
		frappe.db.rollback()
		self.inserting = None


@frappe.whitelist(methods=["POST"])
def start(dry_run: bool) -> None:
	"""Starts an import, or a dry run, in the background with the saved settings."""
	settings = frappe.get_doc(DOCTYPE)
	settings.check_permission("write")
	if settings.is_active():
		frappe.throw(_("An import is already running"))
	settings.update(
		{
			"status": "Queued",
			"dry_run": dry_run,
			"started_on": now_datetime(),
			"finished_on": None,
			"error": None,
			"report": None,
		}
	)
	settings.save()
	frappe.enqueue(run, queue=QUEUE, timeout=JOB_TIMEOUT, job_id=JOB_ID, enqueue_after_commit=True, dry_run=dry_run)


def run(dry_run: bool) -> None:
	settings = frappe.get_doc(DOCTYPE)
	settings.db_set("status", "Running", notify=True, commit=True)
	started_on = get_datetime_str(settings.started_on)[:19]
	report = LoggedReport(settings.business_name, bool(settings.update_existing), None if dry_run else started_on)
	records = SiteRecords(dry_run, started_on)
	try:
		ghl = GHL(settings.get_password("token"), settings.location_id)
		Importer(ghl, records, report, ZoneInfo(get_system_timezone()), settings.business_number).run()
	except Exception as error:
		frappe.db.rollback()
		details = strip_html(str(error)) or type(error).__name__
		if records.inserting:
			details = f"{records.inserting}: {details}"
		if not dry_run:
			log(started_on, "Error", f"The run stopped. {details}")
		finish(dry_run, report.render(records.created), details)
		raise  # Frappe keeps the traceback in the Error Log
	finish(dry_run, report.render(records.created))


def finish(dry_run: bool, report: str, error: str | None = None) -> None:
	"""Shows the run's result on the screen and keeps its report as a private file there."""
	# Read again: the settings may have been saved while the import ran.
	settings = frappe.get_doc(DOCTYPE)
	finished_on = now_datetime()
	kind = "dry-run" if dry_run else "import"
	content = f"{report}\n## Stopped by an error\n\n{error}\n" if error else report
	frappe.new_doc(
		"File",
		file_name=f"ghl-{kind}-{finished_on:%Y-%m-%d-%H%M%S}.md",
		attached_to_doctype=DOCTYPE,
		attached_to_name=DOCTYPE,
		is_private=1,
		content=content,
	).insert(ignore_permissions=True)
	settings.db_set(
		{
			"status": "Failed" if error else "Finished",
			"finished_on": finished_on,
			"error": error,
			"report": report,
		},
		notify=True,
		commit=True,
	)
