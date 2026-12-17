"""MRF (Manpower Requisition on HRMS Job Requisition): the TAT rule for a designation, who may raise one,
and who decides.

Who raises (ESSP §5.1): the HOD of the department (Department.custom_hod, over the department subtree),
the management role named in Future HR Settings (any department), and users holding the requester role
named there (`mrf_requester_role`, any department).
Only HR Managers decide (future.hr.mrf.permissions)."""

import frappe
from frappe import _
from frappe.utils import cint

from future.hr.performance import policy as base
from future.hr.performance.permissions import _hod_departments, _own

DOCTYPE = "Job Requisition"
TYPES = ("New Position", "Replacement")
CATEGORIES = ("Executive", "Associate Manager", "Managerial")
DEFAULT_TAT = ("Executive", 30)


def tat_rules() -> list:
	"""The MRF TAT rows of Future HR Settings."""
	return list(base.settings().get("mrf_tat_rules") or [])


def tat_for(designation: str | None, rows: list | None = None) -> tuple[str, int]:
	"""(category, days) for the designation: its own row; else the blank-designation "Executive" row;
	else the first blank-designation row; else ("Executive", 30). `rows`: the TAT rows when already read
	(a list of designations reads the settings once)."""
	rules = tat_rules() if rows is None else rows
	if designation:
		row = next((r for r in rules if r.designation == designation), None)
		if row:
			return row.category, cint(row.days)
	defaults = [r for r in rules if not r.designation]
	row = next((r for r in defaults if r.category == DEFAULT_TAT[0]), None) or (
		defaults[0] if defaults else None
	)
	return (row.category, cint(row.days)) if row else DEFAULT_TAT


def validate_tat_rules(rows) -> None:
	"""Future HR Settings: TAT days above 0; a designation listed once; one blank-designation row per
	category (either would make the rule that applies depend on row order)."""
	seen = set()
	for row in rows:
		if cint(row.days) <= 0:
			frappe.throw(_("MRF TAT row {0}: TAT Days must be more than 0.").format(row.idx))
		key = row.designation or ("", row.category)
		if key in seen:
			frappe.throw(
				_("MRF TAT row {0}: {1} is listed twice.").format(
					row.idx, row.designation or _("the default for {0}").format(_(row.category))
				)
			)
		seen.add(key)


def requester_role() -> str | None:
	return base.settings().mrf_requester_role


def can_raise(user: str, department: str | None) -> bool:
	"""Management and the requester role: any department; an HOD: the departments they head and below."""
	if not department:
		return False
	if base.is_management(user):
		return True
	role = requester_role()
	if role and role in frappe.get_roles(user):
		return True
	return department in _hod_departments(_own(user))
