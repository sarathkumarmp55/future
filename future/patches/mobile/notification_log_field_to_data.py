import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from future.mobile.custom_fields import CUSTOM_FIELDS, convert_notification_log_field

DOCTYPE = "PWA Notification"


def execute():
	"""PWA Notification.hr_api_notification_log becomes Data instead of a Link to Notification Log
	(Plan 5 final review M8). Both are varchar(140): the column and its values are unchanged.
	Idempotent; after_migrate's ensure_custom_fields does the same."""
	convert_notification_log_field()
	create_custom_fields({DOCTYPE: CUSTOM_FIELDS[DOCTYPE]}, update=True)
	frappe.clear_cache(doctype=DOCTYPE)
