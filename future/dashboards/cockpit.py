"""Data for the Future cockpit dashboards (workspace blocks, see future.setup.cockpit_dashboards).

The dashboards add their figures up in the browser from plain rows, so get_list returns rows of the
doctypes the dashboards use, under the user's own permissions (frappe.get_list): a doctype the user
cannot read answers 403 and the dashboard shows "no access" on that panel. Only plain fields the user
may read are returned; the company picked on the dashboard filters every doctype that has a company."""

import re

import frappe
from frappe import _

# Every doctype a dashboard reads (public/js/future_cockpit_configs.js).
DOCTYPES = frozenset(
	(
		"Appraisal",
		"Employee",
		"Employee Advance",
		"Employee Checkin",
		"Employee Performance Feedback",
		"Expense Claim",
		"Goal",
		"GST Return Log",
		"Interview",
		"Job Applicant",
		"Job Offer",
		"Job Opening",
		"Journal Entry",
		"Lead",
		"Leave Application",
		"Opportunity",
		"Payment Entry",
		"Payroll Entry",
		"Program Enrollment",
		"Purchase Invoice",
		"Quotation",
		"Salary Slip",
		"Sales Invoice",
		"Sales Order",
		"Student",
	)
)
STANDARD_FIELDS = frozenset(("name", "creation", "modified", "owner", "modified_by", "docstatus"))
MAX_ROWS = 60000
FIELDNAME = re.compile(r"^[a-z][a-z0-9_]*$")
ORDER_BY = re.compile(r"^([a-z][a-z0-9_]*)( (asc|desc))?$", re.IGNORECASE)


@frappe.whitelist()
def get_companies() -> dict:
	"""The companies the user can read (name, abbr, currency) and the one to start with."""
	rows = frappe.get_list("Company", fields=["name", "abbr", "default_currency"], order_by="name asc")
	companies = [{"name": r.name, "abbr": r.abbr, "currency": r.default_currency} for r in rows]
	names = {c["name"] for c in companies}
	default = frappe.defaults.get_user_default("Company") or frappe.defaults.get_global_default("company")
	return {"companies": companies, "default": default if default in names else None}


@frappe.whitelist()
def get_list(
	doctype: str,
	fields: list | str | None = None,
	filters: list | str | None = None,
	company: str | None = None,
	order_by: str | None = None,
	limit_page_length: int | None = None,
) -> list[dict]:
	if doctype not in DOCTYPES:
		frappe.throw(_("Not a dashboard doctype: {0}").format(doctype), frappe.PermissionError)
	if not frappe.has_permission(doctype, "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	fields = frappe.parse_json(fields) if isinstance(fields, str) else (fields or ["name"])
	filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or [])
	meta = frappe.get_meta(doctype)
	readable = set(meta.get_permlevel_access("read") or [0])
	for fieldname in fields:
		if not isinstance(fieldname, str) or not FIELDNAME.match(fieldname):
			frappe.throw(_("Invalid field: {0}").format(fieldname))
		if fieldname in STANDARD_FIELDS:
			continue
		df = meta.get_field(fieldname)
		if not df:
			frappe.throw(_("{0} has no field {1}").format(doctype, fieldname))
		if df.permlevel not in readable:
			frappe.throw(_("Not permitted to read {0}").format(fieldname), frappe.PermissionError)

	if not isinstance(filters, list):
		frappe.throw(_("Filters must be a list"))
	filters = list(filters)
	if company and meta.has_field("company"):
		filters.append(["company", "=", company])

	if not order_by or not ORDER_BY.match(order_by.strip()):
		order_by = "creation desc"
	limit = int(limit_page_length or 0)
	limit = MAX_ROWS if limit <= 0 else min(limit, MAX_ROWS)

	return frappe.get_list(
		doctype, fields=fields, filters=filters, order_by=order_by, limit_page_length=limit
	)
