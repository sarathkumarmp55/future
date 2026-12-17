"""My Team: the employees a user manages, with work details only (spec §14).

Rows come from the scope engine for a user Employee Access restricts, from every employee for HR and other
unrestricted users, and from Future Connect's team rule while the switch is off (HR sees all). Restricted
users cannot read Employee records, so the rows are read here with frappe.get_all for the in-scope names
only; the columns hold no personal, bank, PAN, date-of-birth or salary field."""

import frappe
from frappe import _

from future.hr.access import scope
from future.hr.access.settings import is_restricted

FIELDS = (
	"name",
	"employee_name",
	"designation",
	"department",
	"date_of_joining",
	"reports_to",
	"leave_approver",
	"company_email",
	"cell_number",
	"status",
	"custom_payroll_group",
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return _columns(), _rows(frappe.session.user, filters)


def _names(user: str) -> list[str] | None:
	"""The employees to list, or None for all of them."""
	if is_restricted(user):
		return scope.team_employees(user)
	if is_restricted(user, ignore_switch=True):
		# switch off: the Connect rule (reporting manager, leave approver, HOD subtree), any status so the
		# Status filter behaves as it does with the switch on
		own = scope.own_employees(user)
		return sorted(scope.team_members(user, own, {"name": ("not in", own)} if own else {}))
	return None


def _rows(user: str, filters) -> list[dict]:
	where = {}
	names = _names(user)
	if names is not None:
		if not names:
			return []
		where["name"] = ("in", names)
	if filters.get("status"):
		where["status"] = filters.status
	if filters.get("department"):
		where["department"] = filters.department
	rows = frappe.get_all(
		"Employee", filters=where, fields=list(FIELDS), order_by="employee_name asc, name asc"
	)
	return [
		{
			"employee": r.name,
			"employee_name": r.employee_name,
			"designation": r.designation,
			"department": r.department,
			"date_of_joining": r.date_of_joining,
			"reports_to": r.reports_to,
			"leave_approver": r.leave_approver,
			"company_email": r.company_email,
			"cell_number": r.cell_number,
			"status": r.status,
			"group": r.custom_payroll_group,
		}
		for r in rows
	]


def _columns() -> list[dict]:
	def col(fieldname, label, fieldtype="Data", width=130, options=None):
		return {
			"fieldname": fieldname,
			"label": _(label),
			"fieldtype": fieldtype,
			"width": width,
			**({"options": options} if options else {}),
		}

	return [
		col("employee", "Employee ID", width=120),
		col("employee_name", "Name", width=180),
		col("designation", "Designation", "Data", 150),
		col("department", "Department", "Data", 160),
		col("date_of_joining", "Date of Joining", "Date", 120),
		col("reports_to", "Reports To", "Data", 120),
		col("leave_approver", "Leave Approver", "Data", 180),
		col("company_email", "Company Email", "Data", 200),
		col("cell_number", "Cell Number", "Data", 120),
		col("status", "Status", "Data", 90),
		col("group", "Group", "Data", 100),
	]
