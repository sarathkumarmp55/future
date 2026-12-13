import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from future.mobile.custom_fields import CUSTOM_FIELDS, convert_notification_log_field
from future.mobile.notifications.events import classify_message

DOCTYPE = "PWA Notification"
BATCH_SIZE = 500


def execute():
	"""PWA Notifications inserted before hr_api classified them at insert (Plan 5 N2) get their
	`hr_api_event` from their message, as `classify` would have set it.

	- Rows already classified are never touched (only NULL or empty events are read); a second run
	  finds nothing. `modified` is kept.
	- In batches of BATCH_SIZE by ascending name (keyset), each committed (not under tests).
	- Existing rows predate the announcement mirror (N1): nothing is mirrored retroactively, so no
	  row becomes "announcement".
	- Patches run before after_migrate creates hr_api's custom fields, so this one creates the
	  PWA Notification fields first (idempotent)."""
	convert_notification_log_field()  # a site that created the field as a Link (final review M8)
	create_custom_fields({DOCTYPE: CUSTOM_FIELDS[DOCTYPE]}, update=True)
	frappe.clear_cache(doctype=DOCTYPE)
	last = None
	while True:
		# Keyset pagination (names are autoincrement integers): each batch starts after the last
		# one instead of rescanning the rows already classified.
		filters = {"hr_api_event": ("is", "not set")}
		if last is not None:
			filters["name"] = (">", last)
		rows = frappe.get_all(
			DOCTYPE,
			filters=filters,
			fields=["name", "message"],
			order_by="name asc",
			limit=BATCH_SIZE,
		)
		if not rows:
			return
		last = rows[-1].name
		by_event = {}
		for row in rows:
			by_event.setdefault(classify_message(row.message), []).append(row.name)
		for event, names in by_event.items():
			frappe.db.set_value(
				DOCTYPE, {"name": ("in", names)}, "hr_api_event", event, update_modified=False
			)
		if not frappe.flags.in_test:
			frappe.db.commit()
		if len(rows) < BATCH_SIZE:
			return
