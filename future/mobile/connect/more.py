"""The More section: social links, who to call for help, and the published courses."""

import frappe
from frappe.utils import get_url

from future.mobile.connect.context import connect_api, current_employee, get_settings

SOCIAL = ("instagram", "facebook", "linkedin", "youtube", "website")


def _person(name, phone, email=None) -> dict:
	out = {"name": name or None, "phone": phone or None}
	if email is not None:
		out["email"] = email or None
	return out


def _contact(settings, prefix: str) -> dict:
	return _person(
		settings.get(f"{prefix}_contact_name"),
		settings.get(f"{prefix}_contact_phone"),
		settings.get(f"{prefix}_contact_email"),
	)


def _user_person(user: str | None) -> dict | None:
	"""Name and phone of a login: its employee's cell number when it has one, else the user's mobile."""
	if not user:
		return None
	emp = frappe.db.get_value("Employee", {"user_id": user}, ["employee_name", "cell_number"], as_dict=True)
	if emp:
		return _person(emp.employee_name, emp.cell_number)
	u = frappe.db.get_value("User", user, ["full_name", "mobile_no"], as_dict=True)
	return _person(u.full_name, u.mobile_no) if u else None


def _hod(department: str | None, employee: str | None = None) -> dict | None:
	"""The employee's HOD (their own, else the department's), else the department's first leave approver."""
	from future.hr import hod as hod_lookup

	hod = hod_lookup.own_hod(employee)
	if not hod and department and frappe.get_meta("Department").has_field("custom_hod"):
		hod = frappe.db.get_value("Department", department, "custom_hod")
	if hod:
		emp = frappe.db.get_value("Employee", hod, ["employee_name", "cell_number"], as_dict=True)
		if emp:
			return _person(emp.employee_name, emp.cell_number)
	if not department:
		return None
	approver = frappe.db.get_value(
		"Department Approver",
		{"parent": department, "parentfield": "leave_approvers"},
		"approver",
		order_by="idx asc",
	)
	return _user_person(approver)


def _courses() -> list[dict]:
	rows = frappe.get_all(
		"Connect Course",
		filters={"published": 1},
		fields=["name", "title", "program", "description", "fees", "brochure", "video_url"],
		order_by="title asc",
		ignore_permissions=True,
	)
	for r in rows:
		b = r.brochure
		r["brochure"] = None if not b or b.startswith("/private/") else get_url(b)
	return rows


@connect_api(methods=["GET"])
def info() -> dict:
	me = current_employee()
	settings = get_settings()
	manager = None
	if me.reports_to:
		m = frappe.db.get_value("Employee", me.reports_to, ["employee_name", "cell_number"], as_dict=True)
		manager = _person(m.employee_name, m.cell_number) if m else None
	return {
		"social_links": {k: settings.get(f"{k}_url") or None for k in SOCIAL},
		"help": {
			"hr": _contact(settings, "hr"),
			"it": _contact(settings, "it"),
			"support_email": settings.get("support_email") or None,
			"hod": _hod(me.department, me.name),
			"reporting_manager": manager,
		},
		"courses": _courses(),
	}
