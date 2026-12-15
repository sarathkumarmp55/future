"""Notice period and recommender rules for resignations. Every number comes from Future HR Settings."""

from datetime import date

import frappe
from frappe.utils import add_days, cint, date_diff, getdate

SETTINGS = "Future HR Settings"
CLOSED_STATUSES = ("Rejected", "Relieved")


def settings() -> frappe._dict:
	"""Future HR Settings as a dict (not cached, so a saved change applies at once).

	A site whose settings were saved before the resignation fields existed has no stored value for
	them (Frappe applies defaults only when a Single has no rows at all), so a missing value falls
	back to the field's default from the doctype."""
	conf = frappe._dict(frappe.get_single(SETTINGS).as_dict())
	stored = frappe.db.get_singles_dict(SETTINGS)
	for df in frappe.get_meta(SETTINGS).fields:
		if df.fieldname.startswith("resignation_") and stored.get(df.fieldname) in (None, "") and df.default:
			conf[df.fieldname] = cint(df.default) if df.fieldtype in ("Int", "Check") else df.default
	return conf


def is_hod(employee: str) -> bool:
	return bool(frappe.db.exists("Department", {"custom_hod": employee}))


def notice_days_for(employee: str) -> int:
	"""Head of any department -> HOD days; else the designation's rule; else the default."""
	conf = settings()
	if is_hod(employee):
		return int(conf.resignation_notice_days_hod or 0)
	designation = frappe.db.get_value("Employee", employee, "designation")
	if designation:
		for row in conf.resignation_notice_rules or []:
			if row.designation == designation:
				return int(row.notice_days or 0)
	return int(conf.resignation_notice_days_default or 0)


def calc_lwd(resignation_date, notice_days: int) -> date:
	return getdate(add_days(resignation_date, int(notice_days or 0)))


def notice_from_lwd(resignation_date, lwd) -> int:
	return date_diff(lwd, resignation_date)


def open_resignation(employee: str) -> str | None:
	"""Name of the employee's resignation that is not yet Rejected or Relieved."""
	return frappe.db.get_value(
		"Resignation", {"employee": employee, "status": ("not in", CLOSED_STATUSES)}, "name"
	)


def _active_user(employee: str | None) -> tuple[str | None, bool]:
	"""(user, is_active_employee): the linked user only when it is enabled."""
	status, user = frappe.db.get_value("Employee", employee, ["status", "user_id"])
	if status != "Active":
		return None, False
	if user and frappe.db.get_value("User", user, "enabled"):
		return user, True
	return None, True


def _department_hod(department: str | None) -> str | None:
	"""custom_hod of the department, or of its nearest ancestor that has one."""
	if not department:
		return None
	bounds = frappe.db.get_value("Department", department, ["lft", "rgt"])
	if not bounds:
		return None
	lft, rgt = bounds
	found = frappe.get_all(
		"Department",
		filters={"lft": ("<=", lft), "rgt": (">=", rgt), "custom_hod": ("is", "set")},
		fields=["custom_hod"],
		order_by="lft desc",
		limit=1,
	)
	return found[0].custom_hod if found else None


def recommenders(employee: str) -> tuple[str | None, str | None, list[str]]:
	"""(rm_user, hod_user, skip_reasons): who recommends, and why a step is skipped."""
	reasons: list[str] = []
	reports_to, department = frappe.db.get_value("Employee", employee, ["reports_to", "department"])

	rm_user = None
	if not reports_to:
		reasons.append("No reporting manager set")
	else:
		rm_user, active = _active_user(reports_to)
		if not active:
			reasons.append("Reporting manager is not active")
		elif not rm_user:
			reasons.append("Reporting manager has no user account")

	hod_user = None
	hod = _department_hod(department)
	if not hod:
		reasons.append("No HOD set for the department")
	elif hod == employee:
		reasons.append("Employee is their own HOD")
	elif hod == reports_to:
		reasons.append("HOD is the same as the reporting manager")
	else:
		hod_user, active = _active_user(hod)
		if not active:
			reasons.append("HOD is not active")
		elif not hod_user:
			reasons.append("HOD has no user account")
	return rm_user, hod_user, reasons
