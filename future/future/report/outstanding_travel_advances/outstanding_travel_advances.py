"""Outstanding Travel Advances: every advance of an approved Travel Request still to settle (paid out less
claimed less returned), with the working days since the trip ended and how many of them are past the
settlement days (Future HR Settings > Travel & Reimbursement). See future.hr.travel.settlement."""

import frappe
from frappe import _
from frappe.utils import cint, flt

from future.hr.travel import settlement


def execute(filters=None):
	filters = frappe._dict(filters or {})
	frappe.has_permission("Employee Advance", "report", throw=True)
	rows = settlement.outstanding(filters=filters, permitted=True)
	if cint(filters.get("overdue_only")):
		rows = [r for r in rows if r.days_overdue > 0]
	if rows:
		rows.append(_total(rows))
	message = _("Settle within {0} working days of the trip's end.").format(settlement.settlement_days())
	return _columns(), rows, message


MONEY = ("advance_amount", "paid_amount", "claimed_amount", "return_amount", "pending_amount")


def _total(rows) -> dict:
	"""The total row: the money columns only (a sum of day counts means nothing)."""
	currencies = {r.currency for r in rows}
	total = {"employee_name": _("Total"), "currency": currencies.pop() if len(currencies) == 1 else None}
	for field in MONEY:
		total[field] = sum(flt(r.get(field)) for r in rows)
	return total


def _columns() -> list[dict]:
	return [
		{
			"fieldname": "employee",
			"label": _("Employee"),
			"fieldtype": "Link",
			"options": "Employee",
			"width": 120,
		},
		{"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 160},
		{
			"fieldname": "travel_request",
			"label": _("Travel Request"),
			"fieldtype": "Link",
			"options": "Travel Request",
			"width": 160,
		},
		{"fieldname": "trip_end", "label": _("Trip End"), "fieldtype": "Date", "width": 100},
		{
			"fieldname": "employee_advance",
			"label": _("Employee Advance"),
			"fieldtype": "Link",
			"options": "Employee Advance",
			"width": 160,
		},
		{
			"fieldname": "currency",
			"label": _("Currency"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
		{
			"fieldname": "advance_amount",
			"label": _("Advance"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 110,
		},
		{
			"fieldname": "paid_amount",
			"label": _("Paid"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 110,
		},
		{
			"fieldname": "claimed_amount",
			"label": _("Claimed"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 110,
		},
		{
			"fieldname": "return_amount",
			"label": _("Returned"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 110,
		},
		{
			"fieldname": "pending_amount",
			"label": _("Pending"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 110,
		},
		{"fieldname": "working_days", "label": _("Working Days Since Trip"), "fieldtype": "Int", "width": 90},
		{"fieldname": "days_overdue", "label": _("Days Overdue"), "fieldtype": "Int", "width": 90},
	]
