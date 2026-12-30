app_name = "adm_crm"
app_title = "ADM CRM"
app_publisher = "Advanced Digital Marketing"
app_description = "Two-way SMS and SAS call forwarding for Frappe CRM over Twilio"
app_license = "agpl-3.0"

required_apps = ["crm"]

export_python_type_annotations = True
require_type_annotated_api_methods = True

after_install = "adm_crm.install.after_install"
after_migrate = "adm_crm.install.after_migrate"

# Adds the texts to the Activity tab of leads and deals.
override_whitelisted_methods = {
	"crm.api.activities.get_activities": "adm_crm.sms.activities.get_activities",
}

# A record can be deleted although the import's log names it.
ignore_links_on_delete = ["GoHighLevel Import Log"]

# Links the GoHighLevel Import screen from Frappe CRM's app menu. Frappe CRM adds it to its settings on migrate.
# It draws only its own items as standard ones, so this one is a plain link.
standard_dropdown_items = [
	{
		"name1": "gohighlevel_import",
		"label": "GoHighLevel Import",
		"type": "Route",
		"icon": "download",
		"route": "/desk/gohighlevel-import",
		"is_standard": 0,
	},
]
