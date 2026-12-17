"""Employee Access permission hooks, registered on the "*" keys beside Salary Privacy (both can only narrow).

For a restricted user (future.hr.access.settings.is_restricted) every Employee-linked doctype is narrowed
to the user's own employees; the Employee Access Rule of a doctype adds team read and own create / write /
submit / cancel, and names the approver field whose user keeps read, write and submit on that document
(never delete or cancel). Employee-linked means the rule's employee_field, or else a field named
`employee`, is a Link to Employee. Employee is own-only on `name` (the team uses the My Team report),
and Holiday List is narrowed to the lists of in-scope employees. Doctypes marked handled elsewhere,
child tables, singles and doctypes without an Employee link are left alone: "" / True, because any
falsy has_permission result denies.

The hooks take `user` from their arguments: HRMS checks the approver's permission while another user
is signed in."""

import frappe

from future.hr.access import scope
from future.hr.access.settings import DERIVED_EMPLOYEE_DOCTYPE, HANDLED_ELSEWHERE, is_restricted, rule_for

EMPLOYEE = "Employee"
CHECKIN = "Employee Checkin"
# HR Policy has its own hooks; it sits with the doctypes the module hooks govern, whatever the table says
ALWAYS_ELSEWHERE = frozenset((*HANDLED_ELSEWHERE, "HR Policy"))
READ_PTYPES = frozenset(("read", "select", "print", "email", "report", "export"))
APPROVER_PTYPES = READ_PTYPES | {"write", "submit"}
# the rule flag that lets the owner use each right; any right not here is refused to restricted users
OWN_FLAG = {
	"create": "own_create",
	"write": "own_write",
	"submit": "own_submit",
	"cancel": "own_cancel",
	# amending makes a new document; deleting is for the drafts one may create
	"amend": "own_create",
	"delete": "own_create",
}


def _target(doctype: str | None) -> frappe._dict | None:
	"""How the doctype is narrowed (field, rule, team, approver field), or None when it is not governed."""
	if not doctype or doctype in ALWAYS_ELSEWHERE:
		return None
	rule = rule_for(doctype)
	if rule and rule.handled_elsewhere:
		return None
	meta = frappe.get_meta(doctype)
	if meta.istable or meta.issingle or meta.get("is_virtual"):
		return None
	rule = rule or frappe._dict()
	if doctype == DERIVED_EMPLOYEE_DOCTYPE:
		return frappe._dict(field="name", rule=rule, team=bool(rule.team_read), approver="", derived=True)
	if doctype == EMPLOYEE:  # own record only (§14)
		return frappe._dict(field="name", rule=rule, team=False, approver="", derived=False)
	field = (rule.employee_field or "").strip() or "employee"
	df = meta.get_field(field)
	if not df or df.fieldtype != "Link" or df.options != EMPLOYEE:
		return None
	approver = (rule.approver_field or "").strip()
	if approver and not meta.has_field(approver):
		approver = ""
	return frappe._dict(field=field, rule=rule, team=bool(rule.team_read), approver=approver, derived=False)


def _employees(user: str, team: bool) -> list[str]:
	own = scope.own_employees(user)
	return [*own, *scope.team_employees(user)] if team else list(own)


def holiday_lists(user: str, team: bool) -> list[str]:
	"""The holiday lists of the user's in-scope employees: every list HRMS assigns them or their company
	(Holiday List Assignment, the source of get_holiday_list_for_employee, so past and current lists),
	their holiday_list field, and their companies' default lists. Cached for the request."""
	key = ("holiday_lists", user, bool(team))
	cache = scope._cache()
	if key in cache:
		return cache[key]
	from hrms.utils.holiday_list import get_holiday_list_assignments

	employees = _employees(user, team)
	names: set[str] = set()
	if employees:
		rows = frappe.get_all(
			EMPLOYEE, filters={"name": ("in", employees)}, fields=["name", "company", "holiday_list"]
		)
		companies = sorted({row.company for row in rows if row.company})
		names.update(row.holiday_list for row in rows)
		assignments = get_holiday_list_assignments([*employees, *companies])
		names.update(a.holiday_list for found in assignments.values() for a in found)
		if companies:
			names.update(
				frappe.get_all("Company", filters={"name": ("in", companies)}, pluck="default_holiday_list")
			)
	cache[key] = sorted(name for name in names if name)
	return cache[key]


def _in(column: str, values: list[str]) -> str:
	return f"{column} in ({', '.join(frappe.db.escape(value) for value in values)})"


def query_conditions(user: str | None = None, doctype: str | None = None) -> str:
	"""permission_query_conditions for "*": rows of in-scope employees, or routed to the user to approve."""
	user = user or frappe.session.user
	if not is_restricted(user):
		return ""
	target = _target(doctype)
	if not target:
		return ""
	table = f"`tab{doctype}`"
	values = holiday_lists(user, target.team) if target.derived else _employees(user, target.team)
	parts = [_in(f"{table}.`{target.field}`", values)] if values else []
	if target.approver:
		parts.append(f"{table}.`{target.approver}` = {frappe.db.escape(user)}")
	return f"({' or '.join(parts)})" if parts else "1=0"


def has_permission(doc, ptype: str | None = None, user: str | None = None, debug: bool = False) -> bool:
	"""has_permission for "*". True for anything not governed: controllers can only deny."""
	user = user or frappe.session.user
	if not is_restricted(user):
		return True
	target = _target(doc.doctype)
	if not target:
		return True
	ptype = ptype or "read"
	if ptype == "share":
		return False  # a DocShare would grant the document past these rules
	value = doc.get(target.field)
	if not value:
		if doc.get("creation") and not doc.get("__islocal"):
			return False  # a saved row of no employee is outside the list view too
		# a blank new form: nothing to leak; what it becomes is checked once its employee is set
		return ptype in READ_PTYPES or bool(target.rule.get(OWN_FLAG.get(ptype, "")))

	if target.derived:
		return ptype in READ_PTYPES and value in holiday_lists(user, target.team)
	if target.approver and ptype in APPROVER_PTYPES and doc.get(target.approver) == user:
		return True
	if ptype in READ_PTYPES:
		return value in _employees(user, target.team)
	flag = OWN_FLAG.get(ptype)
	if not flag or not target.rule.get(flag) or value not in scope.own_employees(user):
		return False
	if doc.doctype == CHECKIN and ptype == "create":
		return bool(frappe.db.get_single_value("HR Settings", "allow_employee_checkin_from_mobile_app"))
	return True
