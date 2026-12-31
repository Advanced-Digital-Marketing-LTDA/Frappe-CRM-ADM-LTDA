import frappe
from hypothesis import given
from hypothesis import strategies as st

from adm_crm import install
from adm_crm.tests.generators import messages
from adm_crm.tests.site import SiteCase, on_site

RECORDS = ("CRM Lead", "CRM Deal")
IMPORTED = (*RECORDS, "Contact", "CRM Organization", "CRM Call Log", "FCRM Note")
MENU_ITEM = "gohighlevel_import"
scripts = st.fixed_dictionaries(
	{"script": messages, "enabled": st.integers(0, 1), "view": st.sampled_from(["Form", "List"])}
)


class TestInstall(SiteCase):
	def button_script(self, doctype: str):
		"""The one script that adds the Text button to these records."""
		[name] = frappe.get_all(
			"CRM Form Script", {"dt": doctype, "script": ("like", "%adm-sms:open%")}, pluck="name"
		)
		return frappe.get_doc("CRM Form Script", name)

	# rule: R-install-1
	@on_site
	@given(st.sampled_from(RECORDS), scripts, st.booleans(), st.booleans())
	def test_a_deploy_puts_back_the_text_button_and_the_sms_source(
		self, doctype, edit, button_deleted, source_deleted
	):
		frappe.new_doc("CRM Form Script", name="Own script", dt=doctype, view="Form", script="own").insert(
			set_name="Own script"
		)
		script = self.button_script(doctype)
		if button_deleted:
			frappe.db.delete("CRM Form Script", script.name)
		else:
			frappe.db.set_value("CRM Form Script", script.name, edit)
		if source_deleted:
			frappe.db.delete("CRM Lead Source", "SMS")
		install.after_migrate()
		for record in RECORDS:
			shown = self.button_script(record)
			self.assertEqual((shown.view, shown.enabled), ("Form", 1))
			self.assertRegex(shown.script, rf"^class {record.replace(' ', '')} ")
		self.assertTrue(frappe.db.exists("CRM Lead Source", "SMS"))
		self.assertEqual(frappe.db.get_value("CRM Form Script", "Own script", "script"), "own")

	# rule: R-install-2
	@on_site
	@given(st.sampled_from(IMPORTED), messages, st.integers(0, 1), st.booleans())
	def test_a_deploy_puts_back_the_fields_of_the_app(self, doctype, label, changed, deleted):
		own = {"dt": doctype, "fieldname": ("in", ["ghl_id", "forwarded_to"])}
		shown = ["fieldname", "label", "read_only", "unique"]
		fields = frappe.get_all("Custom Field", own, ["name", *shown])
		for field in fields:
			if deleted:
				frappe.db.delete("Custom Field", field.name)
			else:
				frappe.db.set_value("Custom Field", field.name, {"label": label, "read_only": changed})
		install.after_migrate()
		now = frappe.get_all("Custom Field", own, shown)
		self.assertCountEqual(now, [{key: field[key] for key in shown} for field in fields])
		self.assertEqual([field.unique for field in now if field.fieldname == "ghl_id"], [1])
		self.assertTrue(all(field.read_only for field in now))
		record = frappe.new_doc(doctype, ghl_id=label)
		self.assertIsNone(frappe.copy_doc(record, ignore_no_copy=False).ghl_id)

	# rule: R-install-3
	@on_site
	@given(st.integers(0, 2), st.booleans())
	def test_the_app_menu_links_the_import_screen_once(self, installs, removed):
		menu = frappe.get_doc("FCRM Settings")
		others = [item.name1 for item in menu.dropdown_items if item.name1 != MENU_ITEM]
		if removed:
			menu.dropdown_items = [item for item in menu.dropdown_items if item.name1 != MENU_ITEM]
			menu.save()
		for _ in range(installs + 1):
			install.after_install()
		items = frappe.get_doc("FCRM Settings").dropdown_items
		self.assertCountEqual([item.name1 for item in items], [*others, MENU_ITEM])
		[route] = [item.route for item in items if item.name1 == MENU_ITEM]
		self.assertEqual(route, "/desk/gohighlevel-import")
		self.assertTrue(frappe.db.exists("DocType", "GoHighLevel Import"))
