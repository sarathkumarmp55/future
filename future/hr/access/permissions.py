"""Employee Access permission hooks, registered on the "*" keys beside Salary Privacy (both can only narrow).

For a restricted user (future.hr.access.settings.is_restricted) every governed doctype is narrowed to the
user's own employees; the Employee Access Rule of a doctype adds team read (read / print / email) and own
create / write / submit / cancel, and names the approver field whose user keeps read, write and submit on
that document (never delete or cancel). Governed (ruling T2-a): a doctype with a rule row, Employee,
Holiday List, and the HRMS app's doctypes, when the rule's employee_field (or else a field named
`employee`) is a Link to Employee. Employee is own-only on `name` (the team uses the My Team report),
except in a Desk link picker whose field ignores user permissions (ruling T2-b); Holiday List is narrowed
to the lists of in-scope employees. Everything else (Sales Person, Instructor, future's own doctypes, ...),
handled-elsewhere doctypes, child tables and singles are left alone: "" / True, because any falsy
has_permission result denies.

The hooks take `user` from their arguments: HRMS checks the approver's permission while another user
is signed in."""

import frappe
from frappe.utils import cint, sbool

from future.hr.access import scope
from future.hr.access.employee_search import name_only_search_meta
from future.hr.access.settings import DERIVED_EMPLOYEE_DOCTYPE, HANDLED_ELSEWHERE, is_restricted, rule_for

EMPLOYEE = "Employee"
CHECKIN = "Employee Checkin"
# HR Policy has its own hooks; it sits with the doctypes the module hooks govern, whatever the table says
ALWAYS_ELSEWHERE = frozenset((*HANDLED_ELSEWHERE, "HR Policy"))
# what the team gets; the owner also gets report / export on their own documents
READ_PTYPES = frozenset(("read", "select", "print", "email"))
OWN_READ_PTYPES = READ_PTYPES | {"report", "export"}
APPROVER_PTYPES = READ_PTYPES | {"write", "submit"}
HRMS = "hrms"
# Desk link-field calls that may search Employee past the own-only rule (T2-b)
PICKER_METHODS = frozenset(("frappe.desk.search.search_link", "frappe.client.validate_link_and_fetch"))
PICKER_MAX_PAGE_LENGTH = 50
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
	if not rule and doctype not in (EMPLOYEE, DERIVED_EMPLOYEE_DOCTYPE) and not _hrms_doctype(meta):
		return None  # T2-a: without a rule row only the HRMS app's doctypes are governed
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


def _hrms_doctype(meta) -> bool:
	return frappe.local.module_app.get(frappe.scrub(meta.module or "")) == HRMS


def _empty(value) -> bool:
	return not value or (isinstance(value, str) and value.strip() in ("", "{}", "[]", "null"))


def employee_picker() -> bool:
	"""Whether this request is a Desk link picker for Employee whose field ignores user permissions (e.g.
	Lead.custom_employee_id): its search and its validation see every employee (T2-b). Only the bare
	search_link / validate_link_and_fetch call qualifies: no custom query (search_widget runs any
	whitelisted one, T2-c), no fields to fetch, no filters, no other search field, a page of at most
	PICKER_MAX_PAGE_LENGTH, and Employee's search fields and title field limited to employee_name, so the
	picker shows only ID and name and cannot be used to read or probe other Employee fields."""
	form = getattr(frappe.local, "form_dict", None) or {}
	if form.get("cmd") not in PICKER_METHODS or form.get("doctype") != EMPLOYEE or form.get("query"):
		return False
	if not sbool(form.get("ignore_user_permissions")):
		return False
	if not all(_empty(form.get(key)) for key in ("fields_to_fetch", "filters", "filter_fields")):
		return False
	if form.get("searchfield") not in (None, "", "name", "employee_name"):
		return False
	page_length = form.get("page_length")
	if not 1 <= (10 if page_length in (None, "") else cint(page_length)) <= PICKER_MAX_PAGE_LENGTH:
		return False
	if not name_only_search_meta():
		return False
	reference, fieldname = form.get("reference_doctype"), form.get("link_fieldname")
	if not reference or not fieldname:
		return False
	from frappe.desk.search import validate_ignore_user_permissions

	try:
		return bool(validate_ignore_user_permissions(reference, fieldname, EMPLOYEE))
	except frappe.ValidationError:
		frappe.clear_last_message()
		return False


def _employees(user: str, team: bool) -> list[str]:
	own = scope.own_employees(user)
	return [*own, *scope.team_employees(user)] if team else list(own)


def holiday_lists(user: str, team: bool) -> list[str]:
	"""The holiday lists of the user's in-scope employees: every list HRMS assigns them or their company
	(Holiday List Assignment, the source of get_holiday_list_for_employee, so past and current lists),
	their holiday_list field, and their companies' default lists. Cached for the request."""
	key = ("holiday_lists", user, bool(team))
	cache = scope.request_cache()
	if key in cache:
		return cache[key]
	from hrms.utils.holiday_list import get_holiday_list_assignments

	employees = _employees(user, team)
	# deliberately wider than today's list: the legacy Employee.holiday_list and past assignments too, so
	# earlier months' attendance and leave stay explainable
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
	if not target or (doctype == EMPLOYEE and employee_picker()):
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
	if ptype in OWN_READ_PTYPES:
		return value in scope.own_employees(user)
	flag = OWN_FLAG.get(ptype)
	if not flag or not target.rule.get(flag) or value not in scope.own_employees(user):
		return False
	if doc.doctype == CHECKIN and ptype == "create":
		return mobile_punching()
	return True


def mobile_punching() -> bool:
	"""HR Settings' allow_employee_checkin_from_mobile_app, read once per request."""
	cache = scope.request_cache()
	if "mobile_punching" not in cache:
		cache["mobile_punching"] = bool(
			frappe.db.get_single_value("HR Settings", "allow_employee_checkin_from_mobile_app")
		)
	return cache["mobile_punching"]
