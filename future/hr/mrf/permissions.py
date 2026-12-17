"""Who decides an MRF and who sees it.

HR Managers decide (approve, ask for a clarification, reject), never on a requisition they raised
themselves. The requester answers clarifications and sees their own requisitions; HR (HR Manager, HR
User), System Managers and management see all. Desk access stays HRMS's role rules (HR User reads, HR
Manager writes); the app's reads and the flow's writes check these rules and save with ignore_permissions."""

import frappe
from frappe import _

from future.hr.performance import policy as base

DECIDER_ROLE = "HR Manager"


def requester_user(doc) -> str | None:
	"""The user of the Employee who raised the requisition."""
	employee = doc.get("requested_by")
	return (employee and frappe.db.get_value("Employee", employee, "user_id")) or None


def is_decider(user: str | None = None) -> bool:
	return DECIDER_ROLE in frappe.get_roles(user or frappe.session.user)


def can_decide(doc, user: str | None = None) -> bool:
	"""An HR Manager who is not the requester."""
	user = user or frappe.session.user
	return is_decider(user) and requester_user(doc) != user


def require_decider(doc) -> None:
	user = frappe.session.user
	if not is_decider(user):
		frappe.throw(_("Only an HR Manager can decide a manpower requisition."), frappe.PermissionError)
	if requester_user(doc) == user:
		frappe.throw(_("You cannot decide your own request."), frappe.PermissionError)


def can_view(doc, user: str | None = None) -> bool:
	user = user or frappe.session.user
	if base.is_hr(user) or base.is_management(user) or "System Manager" in frappe.get_roles(user):
		return True
	return requester_user(doc) == user
