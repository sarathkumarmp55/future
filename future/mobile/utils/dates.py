import frappe
from frappe import _
from frappe.utils import get_datetime, getdate


def parse_date(value):
	"""A date the client sent, as a datetime.date. Anything frappe's getdate cannot read, or reads
	as no date at all ("0000-00-00" and "0001-01-01" give None), is a ValidationError "Invalid
	date." rather than a 500 later on. getdate's own message (an HTML "not a valid date string")
	is dropped from the response. Callers handle a missing value first: getdate("") is today."""
	messages = len(frappe.local.message_log)
	try:
		day = getdate(value)
	except Exception:
		day = None
	del frappe.local.message_log[messages:]
	if not day:
		frappe.throw(_("Invalid date."), frappe.ValidationError)
	return day


def fmt_datetime(value) -> str:
	"""Site-timezone datetime as 'YYYY-MM-DD HH:MM:SS' (no microseconds)."""
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S")
