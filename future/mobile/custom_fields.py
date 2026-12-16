"""Custom Fields and Property Setters hr_api adds to HRMS doctypes (site data, not app fixtures)."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

from future.mobile.utils.request_input import REQUEST_ID_FIELD

CUSTOM_FIELDS = {
	"Employee Checkin": [
		{
			"fieldname": "hr_api_is_mocked",
			"label": "Mock Location",
			"fieldtype": "Check",
			"read_only": 1,
			"insert_after": "longitude",
		},
		{
			"fieldname": "hr_api_accuracy",
			"label": "Location Accuracy (m)",
			"fieldtype": "Float",
			"read_only": 1,
			"insert_after": "hr_api_is_mocked",
		},
	],
	# HRMS has no reject for Attendance Requests: HR's rejection in the app (Plan 3 D2). Only HR
	# sets or clears it (future.mobile.utils.approvers.guard_attendance_rejection); an amendment starts
	# without it.
	"Attendance Request": [
		{
			"fieldname": "hr_api_rejected",
			"label": "Rejected (HR app)",
			"fieldtype": "Check",
			"read_only": 1,
			"no_copy": 1,
			"insert_after": "explanation",
		},
		# Connect Required Updates: why the day needs regularising. Mandatory for new requests (checked
		# in connect.rules.validate_attendance_request, so older requests stay editable); the IN / OUT
		# is asked only when the reason needs it.
		{
			"fieldname": "custom_regularisation_reason",
			"label": "Regularisation Reason",
			"fieldtype": "Link",
			"options": "Regularisation Reason",
			"in_list_view": 1,
			"in_standard_filter": 1,
			"insert_after": "reason",
		},
		{
			"fieldname": "custom_reason_needs_punch",
			"label": "Reason Needs Punch Type",
			"fieldtype": "Check",
			"fetch_from": "custom_regularisation_reason.needs_punch_type",
			"read_only": 1,
			"hidden": 1,
			"no_copy": 1,
			"insert_after": "custom_regularisation_reason",
		},
		{
			"fieldname": "custom_missed_punch",
			"label": "Missed Punch",
			"fieldtype": "Select",
			"options": "\nIN\nOUT",
			"depends_on": "custom_reason_needs_punch",
			"mandatory_depends_on": "custom_reason_needs_punch",
			"insert_after": "custom_reason_needs_punch",
		},
	],
	# Tenure Reviews: the trainee's period, shown only for the trainee employment types. The boot value
	# is set by the Tenure Review desk code; until then only "Trainee" shows it.
	"Employee": [
		{
			"fieldname": "custom_trainee_period_months",
			"label": "Trainee Period (months)",
			"fieldtype": "Select",
			"options": "\n3\n6",
			"depends_on": 'eval:(frappe.boot.tenure_trainee_types||["Trainee"]).includes(doc.employment_type)',
			"insert_after": "employment_type",
		},
	],
	# Me > Documents in Future Connect lists only Employee files HR ticks (default hidden).
	"File": [
		{
			"fieldname": "show_in_app",
			"label": "Show in app",
			"fieldtype": "Check",
			"default": "0",
			"description": "Employee can see this file in the Future Connect app",
			"depends_on": "eval:doc.attached_to_doctype=='Employee'",
			"insert_after": "is_private",
		},
	],
	# Plan 5 N1/N2: what each inbox row is about, set once at insert
	# (future.mobile.notifications.events.classify), and the Notification Log an announcement came from.
	"PWA Notification": [
		{
			"fieldname": "hr_api_event",
			"label": "Event (HR app)",
			"fieldtype": "Select",
			"options": "\nrequest_new\nrequest_approved\nrequest_rejected\nannouncement\nother",
			"read_only": 1,
			"in_standard_filter": 1,
			"no_copy": 1,
			"insert_after": "reference_document_name",
		},
		# Data, not a Link (Plan 5 final review M8): deleting the Notification Log must not be
		# blocked by, nor later fail a save of, the inbox row; readers tolerate a dangling name.
		{
			"fieldname": "hr_api_notification_log",
			"label": "Notification Log",
			"fieldtype": "Data",
			"options": "",
			"read_only": 1,
			"no_copy": 1,
			"insert_after": "hr_api_event",
		},
	],
}

# PD15: the app's one id per form session, sent on every retry of a create, so a create whose
# answer was lost (a timeout after commit) returns the claim or advance it made instead of a second
# one. Unique: a concurrent duplicate fails on the index and is answered with the existing doc.
_REQUEST_ID_FIELD = {
	"fieldname": REQUEST_ID_FIELD,
	"label": "App Request ID",
	"fieldtype": "Data",
	"unique": 1,
	"read_only": 1,
	"no_copy": 1,
	"print_hide": 1,
	"insert_after": "posting_date",
}
CUSTOM_FIELDS["Expense Claim"] = [dict(_REQUEST_ID_FIELD)]
CUSTOM_FIELDS["Employee Advance"] = [dict(_REQUEST_ID_FIELD)]


def ensure_custom_fields():
	"""Idempotent: creates the fields, or updates them in place if they exist."""
	convert_notification_log_field()
	create_custom_fields(CUSTOM_FIELDS, update=True)


def convert_notification_log_field() -> None:
	"""PWA Notification.hr_api_notification_log was a Link to Notification Log (Plan 5 Task 1); it
	is Data now (final review M8). Frappe refuses a Link -> Data change through Custom Field's
	validate, so the row is updated directly: both are varchar(140), the column and its values do
	not change. Idempotent: does nothing once the field is Data (or before it exists)."""
	filters = {"dt": "PWA Notification", "fieldname": "hr_api_notification_log", "fieldtype": "Link"}
	if not frappe.db.exists("Custom Field", filters):
		return
	frappe.db.set_value("Custom Field", filters, {"fieldtype": "Data", "options": ""})
	frappe.clear_cache(doctype="PWA Notification")


# Doctype-level properties hr_api relies on. The request timeline (requests.get) reads status
# changes from Version rows: Leave Application and Expense Claim ship with track_changes off, and
# Attendance Request's, Shift Request's and Employee Advance's (on in HRMS) must stay on.
DOCTYPE_PROPERTIES = {
	"Leave Application": {"track_changes": ("1", "Check")},
	"Attendance Request": {"track_changes": ("1", "Check")},
	"Shift Request": {"track_changes": ("1", "Check")},
	"Expense Claim": {"track_changes": ("1", "Check")},
	"Employee Advance": {"track_changes": ("1", "Check")},
}


def ensure_property_setters():
	"""Idempotent: sets each doctype property unless it already has that value.

	Runs on every install and migrate, so it re-asserts the value even if a site turned it off
	(e.g. track_changes unticked in Customize Form). That override is intentional: the request
	timeline depends on the Version rows."""
	for doctype, properties in DOCTYPE_PROPERTIES.items():
		for prop, (value, property_type) in properties.items():
			if str(frappe.get_meta(doctype).get(prop) or 0) == value:
				continue
			make_property_setter(doctype, None, prop, value, property_type, for_doctype=True)
			frappe.clear_cache(doctype=doctype)
