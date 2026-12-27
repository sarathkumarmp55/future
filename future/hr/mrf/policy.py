"""MRF (Manpower Requisition on HRMS Job Requisition): the TAT rule for a designation, who may raise one,
and who decides.

Who raises (ESSP §5.1): the HOD of the department (Department.custom_hod, over the department subtree),
the management role named in Future HR Settings (any department), users holding the requester role
named there (`mrf_requester_role`, any department), and holders of the verifier role
(`mrf_verifier_role`) for HR's own department (`mrf_hr_department` and below) once it is set.
Who decides at each stage: future.hr.mrf.permissions; the Director of a department: director_for."""

import frappe
from frappe import _
from frappe.utils import cint

from future.hr import hod as hod_lookup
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


def verifier_role() -> str:
	"""The role that verifies an MRF (Future HR Settings, "HR Manager" until set)."""
	return base.settings().mrf_verifier_role or "HR Manager"


def _subtree(department: str | None) -> list[str]:
	"""The department with every department below it."""
	bound = department and frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not bound:
		return []
	return frappe.get_all(
		"Department", filters={"lft": (">=", bound.lft), "rgt": ("<=", bound.rgt)}, pluck="name"
	)


def verifier_departments(user: str) -> list[str]:
	"""HR's own department (`mrf_hr_department`, with the ones below it) for a verifier role holder."""
	conf = base.settings()
	if not conf.mrf_hr_department or (conf.mrf_verifier_role or "HR Manager") not in frappe.get_roles(user):
		return []
	return _subtree(conf.mrf_hr_department)


def can_raise(user: str, department: str | None) -> bool:
	"""Management and the requester role: any department; an HOD: the departments they head and below;
	the verifier role: HR's own department and below."""
	if not department:
		return False
	if base.is_management(user):
		return True
	role = requester_role()
	if role and role in frappe.get_roles(user):
		return True
	own = _own(user)
	return (
		department in _hod_departments(own)
		or department in _member_departments(own)
		or department in verifier_departments(user)
	)


def _member_departments(own: list[str]) -> set[str]:
	"""The departments of the employees whose own HOD (Employee.custom_hod) is one of `own`."""
	members = hod_lookup.members(own, {"status": "Active"})
	if not members:
		return set()
	return set(
		frappe.get_all("Employee", filters={"name": ("in", list(members))}, pluck="department", distinct=True)
	) - {None, ""}


def _enabled_user(user: str | None) -> bool:
	return bool(user) and bool(frappe.db.get_value("User", user, "enabled"))


def director_for(department: str | None, requested_by: str | None) -> str | None:
	"""The user who gives an MRF of this department its Director approval: Department.custom_director,
	walking up the parent departments; else the reporting manager (Employee.reports_to) of the
	department's HOD (Department.custom_hod, walking up) when that user holds the management role; else
	None (then any management-role holder approves). Never the requester (`requested_by`, an Employee):
	a director who raised the MRF is passed over for the next one up."""
	requester = requested_by and frappe.db.get_value("Employee", requested_by, "user_id")
	has_director = frappe.get_meta("Department").has_field("custom_director")
	hod = None
	seen = set()
	current = department
	while current and current not in seen:
		seen.add(current)
		row = frappe.db.get_value(
			"Department",
			current,
			["parent_department", "custom_hod", *(["custom_director"] if has_director else [])],
			as_dict=True,
		)
		if not row:
			break
		director = row.get("custom_director")
		if director and director != requester and _enabled_user(director):
			return director
		hod = hod or row.custom_hod
		current = row.parent_department
	manager = hod and frappe.db.get_value("Employee", hod, "reports_to")
	user = manager and frappe.db.get_value("Employee", manager, "user_id")
	if user and user != requester and _enabled_user(user) and base.is_management(user):
		return user
	return None
