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

