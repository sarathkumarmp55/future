"""Employee search entry points, wrapped for Employee Access (override_whitelisted_methods).

ERPNext's employee_query drops the permission (match) conditions when the link field ignores user
permissions, and applies the client's `filters` to any Employee column. A restricted user could then
binary-search CTC, date of birth or bank details of every employee through the result count. While the
switch is on, a restricted user's Employee search may filter only on ALLOWED_FILTER_FIELDS; anything else
is refused. The search entry points (search_link, search_widget, validate_link_and_fetch) are wrapped
too, because search_widget calls a `query` directly, past override_whitelisted_methods. Unrestricted
users, and everyone while the switch is off, get the originals unchanged."""

import frappe
from frappe import _

from future.hr.access.settings import is_restricted

EMPLOYEE = "Employee"
ALLOWED_FILTER_FIELDS = frozenset(
	("name", "employee_name", "status", "company", "department", "designation", "branch")
)
ERPNEXT_EMPLOYEE_QUERY = "erpnext.controllers.queries.employee_query"
PAYROLL_EMPLOYEE_QUERY = "hrms.payroll.doctype.payroll_entry.payroll_entry.employee_query"
# queries that read Employee whatever doctype the search names
EMPLOYEE_QUERIES = frozenset((ERPNEXT_EMPLOYEE_QUERY, PAYROLL_EMPLOYEE_QUERY))


def filter_fields(filters) -> set[str] | None:
	"""The fieldnames a search's filters test, in dict or list form; None when the shape is unknown."""
	if isinstance(filters, str):
		try:
			filters = frappe.parse_json(filters)
		except ValueError:
			return None
	if not filters:
		return set()
	if isinstance(filters, dict):
		return {str(key) for key in filters}
	if not isinstance(filters, list | tuple):
		return None
	fields: set[str] = set()
	for row in filters:
		if isinstance(row, dict):
			fields.update(str(key) for key in row)
		elif isinstance(row, list | tuple) and len(row) >= 4:
			fields.add(str(row[1]))  # [doctype, field, operator, value]
		elif isinstance(row, list | tuple) and len(row) >= 2:
			fields.add(str(row[0]))  # [field, operator, value]
		else:
			return None
	return fields


def guard_filters(filters, user: str | None = None) -> None:
	"""Refuse a restricted user's Employee search filtering on anything but ALLOWED_FILTER_FIELDS."""
	if not is_restricted(user or frappe.session.user):
		return
	fields = filter_fields(filters)
	if fields is None or fields - ALLOWED_FILTER_FIELDS:
		frappe.throw(_("You cannot filter employees on these fields."), frappe.PermissionError)


def _guard_search(doctype, query, filters) -> None:
	if (doctype == EMPLOYEE and query) or (query and str(query) in EMPLOYEE_QUERIES):
		guard_filters(filters)


@frappe.whitelist()
def employee_query(doctype, txt, searchfield, start, page_len, filters, **kwargs):
	guard_filters(filters)
	return frappe.call(
		ERPNEXT_EMPLOYEE_QUERY,
		doctype=doctype,
		txt=txt,
		searchfield=searchfield,
		start=start,
		page_len=page_len,
		filters=filters,
		**kwargs,
	)


@frappe.whitelist()
def payroll_employee_query(doctype, txt, searchfield, start, page_len, filters, **kwargs):
	guard_filters(filters)
	return frappe.call(
		PAYROLL_EMPLOYEE_QUERY,
		doctype=doctype,
		txt=txt,
		searchfield=searchfield,
		start=start,
		page_len=page_len,
		filters=filters,
		**kwargs,
	)


@frappe.whitelist()
def search_link(doctype, txt, query=None, filters=None, **kwargs):
	from frappe.desk.search import search_link as original

	_guard_search(doctype, query, filters)
	return frappe.call(original, doctype=doctype, txt=txt, query=query, filters=filters, **kwargs)


@frappe.whitelist()
def search_widget(doctype, txt, query=None, filters=None, **kwargs):
	from frappe.desk.search import search_widget as original

	_guard_search(doctype, query, filters)
	return frappe.call(original, doctype=doctype, txt=txt, query=query, filters=filters, **kwargs)


@frappe.whitelist(methods=["GET", "POST"])
def validate_link_and_fetch(doctype, docname, fields_to_fetch=None, query=None, filters=None, **kwargs):
	from frappe.client import validate_link_and_fetch as original

	_guard_search(doctype, query, filters)
	return frappe.call(
		original,
		doctype=doctype,
		docname=docname,
		fields_to_fetch=fields_to_fetch,
		query=query,
		filters=filters,
		**kwargs,
	)
