"""Travel audit (travel policy FHP001, TR-45): a read-only check of what the travel policy needs on this site,
for HR before (and after) the switch goes on. Future HR Settings > Travel & Reimbursement > "Travel audit".

travel_audit() reads, and never writes. It returns {checks: [{key, label, status, count, items, fix}]}:
- `status` "ok", "warn" (the policy works, a line or a level falls back) or "error" (something will be
  refused or stuck until HR fixes it);
- `count` how many records the check found, `items` the first ITEM_LIMIT of them as {name, missing};
- `fix` what HR does, in plain English.

The checks: the switch and Apply Travel Defaults; the HR Head / Finance Head / Management users (set,
enabled, Expense Approver: TR-23); employees without a travel grade and unmapped designations; departments
without a head or a director; missing rate rows and matrix natures without a level; the travel Expense
Claim Types and their accounts; Travel Request permissions and the Employee Advance account; Holiday Lists
for settlement working days; the upload limits; open requests stuck with a disabled approver.
HR Manager / System Manager only."""

import frappe
from frappe import _
from frappe.utils import cint
from hrms.utils.holiday_list import get_holiday_list_assignments

from future.hr.travel import defaults, engine, policy_data
from future.hr.travel.policy import (
	CLAIM_TYPES,
	ENABLED_FIELD,
	GRADES,
	NATURES,
	SETTINGS,
	TABLES,
	odometer_max_bytes,
)
from future.mobile.connect import chain
from future.mobile.utils.approvers import EXPENSE_APPROVER_ROLE

MANAGER_ROLES = ("HR Manager", "System Manager")
ITEM_LIMIT = 50
OK, WARN, ERROR = "ok", "warn", "error"
MB = 1_048_576
# frappe's request limit (site config max_file_size, else 25 MB): a whole multipart claim upload
REQUEST_LIMIT_DEFAULT = 25 * MB
APPROVER_SETTINGS = {
	"travel_hr_head": "HR Head",
	"travel_finance_head": "Finance Head",
	"travel_management_user": "Management user",
}
# who files a Travel Request in the Desk (the app files it for the employee: TR-38)
EMPLOYEE_ROLES = ("Employee", "Employee Self Service")


@frappe.whitelist(methods=["GET"])
def travel_audit() -> dict:
	"""The read-only travel set-up check above."""
	frappe.only_for(MANAGER_ROLES)
	site = _Site()
	return {
		"checks": [
			_switch(),
			_approver_users(),
			_employee_grades(site),
			_employee_logins(site),
			_designations(site),
			_departments(site),
			_rates(site),
			_matrix(),
			_claim_types(site),
			_travel_request_permissions(),
			_advance_accounts(site),
			_holiday_lists(site),
			_upload_limits(),
			_stuck_approvals(),
		]
	}


def _check(key, label, items, fix, bad=ERROR, status=None) -> dict:
	"""One check: `bad` when it found anything (or `status` when given), else ok."""
	items = list(items)
	return {
		"key": key,
		"label": _(label),
		"status": status or (bad if items else OK),
		"count": len(items),
		"items": items[:ITEM_LIMIT],
		"fix": _(fix),
	}


def _item(name, missing) -> dict:
	return {"name": name, "missing": missing}


class _Site:
	"""What several checks read once: the active employees and their companies and departments."""

	def __init__(self):
		self.employees = frappe.get_all(
			"Employee",
			filters={"status": "Active"},
			fields=[
				"name",
				"employee_name",
				"company",
				"department",
				"designation",
				"grade",
				"employee_advance_account",
				"user_id",
			],
			order_by="name asc",
		)
		self.companies = sorted({e.company for e in self.employees if e.company})
		self.departments = sorted({e.department for e in self.employees if e.department})


# -- 1. the switch and Apply Travel Defaults --------------------------------------------------------------


def _switch() -> dict:
	on = cint(frappe.db.get_single_value(SETTINGS, ENABLED_FIELD))
	applied = bool(defaults.applied_entries())
	items = []
	if not applied:
		items.append(_item(_("Apply Travel Defaults"), _("never applied: the rate tables may be empty")))
	if not on:
		items.append(_item(_("Travel policy"), _("switched off: claims and requests follow today's rules")))
	return _check(
		"switch",
		"Travel policy switch and defaults",
		items,
		"Run Apply Travel Defaults (dry run first, then Apply). Turn the travel policy on last, once the "
		"other checks are ok.",
		status=ERROR if not applied else (WARN if not on else OK),
	)


# -- 2. the approver users of the settings (TR-23) -----------------------------------------------------------


def _approver_users() -> dict:
	items = []
	for field, label in APPROVER_SETTINGS.items():
		user = frappe.db.get_single_value(SETTINGS, field)
		if not user:
			items.append(_item(_(label), _("not set")))
			continue
		if not cint(frappe.db.get_value("User", user, "enabled")):
			items.append(_item(_(label), _("{0} is disabled or does not exist").format(user)))
			continue
		if EXPENSE_APPROVER_ROLE not in frappe.get_roles(user):
			items.append(_item(_(label), _("{0} does not have the Expense Approver role").format(user)))
	return _check(
		"approver_users",
		"HR Head, Finance Head and Management users",
		items,
		"Set the HR Head, Finance Head and Management user in Future HR Settings > Travel & Reimbursement, "
		"keep each user enabled and give each the Expense Approver role (the final approver submits the "
		"claim).",
	)


# -- 3. employees without a grade, designations without one -----------------------------------------------


def _designation_grades() -> dict:
	return {
		r.designation: r.grade
		for r in frappe.get_all(
			TABLES["travel_designation_grades"],
			filters={"parent": SETTINGS, "parentfield": "travel_designation_grades"},
			fields=["designation", "grade"],
		)
		if r.grade
	}


def _employee_grades(site) -> dict:
	mapped = _designation_grades()
	items = [
		_item(
			f"{e.name}: {e.employee_name}",
			_("no grade, and designation {0} is not mapped to one").format(e.designation)
			if e.designation
			else _("no grade and no designation"),
		)
		for e in site.employees
		if not e.grade and not mapped.get(e.designation)
	]
	return _check(
		"employee_grades",
		"Active employees without a travel grade",
		items,
		"Set the Grade on the Employee, or map the designation in Travel Grades & Cities. Without a grade "
		"every travel line of the employee needs a policy exception.",
	)


def _employee_logins(site) -> dict:
	"""TR-15: a policy exception is never approved on a claim whose employee has no login."""
	items = [
		_item(f"{e.name}: {e.employee_name}", _("no user linked")) for e in site.employees if not e.user_id
	]
	return _check(
		"employee_logins",
		"Active employees without a user",
		items,
		"Link a user to each employee who claims travel.",
		bad=WARN,
	)


def _designations(site) -> dict:
	mapped = _designation_grades()
	held: dict[str, int] = {}
	for e in site.employees:
		if e.designation and e.designation not in mapped:
			held[e.designation] = held.get(e.designation, 0) + 1
	items = [
		_item(d, _("not in the Designation → Grade table ({0} active employees)").format(n))
		for d, n in sorted(held.items())
	]
	return _check(
		"designations",
		"Designations not mapped to a travel grade",
		items,
		"Add each designation with its grade in Future HR Settings > Travel Grades & Cities, so new "
		"employees with it get their grade.",
		bad=WARN,
	)


# -- 4. departments without a head or a director ---------------------------------------------------------


def _all_have_own_hod(department: str) -> bool:
	"""Every Active employee of the department has their own HOD (Employee.custom_hod), so the department
	needs none."""
	if not frappe.get_meta("Employee").has_field("custom_hod"):
		return False
	active = {"department": department, "status": "Active"}
	return bool(frappe.db.count("Employee", active)) and not frappe.db.count(
		"Employee", {**active, "custom_hod": ("is", "not set")}
	)


def _departments(site) -> dict:
	from future.hr.resignation.policy import _department_hod

	meta = frappe.get_meta("Department")
	has_hod, has_director = meta.has_field("custom_hod"), meta.has_field("custom_director")
	fallback = frappe.db.get_single_value(SETTINGS, "travel_management_user")
	items, unmanaged = [], False
	for department in site.departments:
		missing = []
		if has_hod and not _all_have_own_hod(department):
			hod = _department_hod(department)
			if not hod:
				missing.append(_("no Department Head (HOD)"))
			elif not frappe.db.get_value("Employee", hod, "user_id"):
				missing.append(_("its head {0} has no login").format(hod))
		if has_director and not frappe.db.get_value("Department", department, "custom_director"):
			unmanaged = unmanaged or not fallback
			missing.append(
				_("no Director (Management falls back to {0})").format(fallback)
				if fallback
				else _("no Director and no Management user")
			)
		if missing:
			items.append(_item(department, "; ".join(missing)))
	return _check(
		"departments",
		"Departments without a head or a director",
		items,
		"Set the department's HOD (an employee with a login) and Director. Without a head the Department "
		"Head level is skipped; without a Director the Management user in the settings approves.",
		status=ERROR if unmanaged else None,
		bad=WARN,
	)


# -- 5. rate rows and the matrix ----------------------------------------------------------------------------


def _rates(site) -> dict:
	t = engine.tables()
	grades = [g for g in GRADES if frappe.db.exists("Employee Grade", g)]
	grades += sorted({e.grade for e in site.employees if e.grade} - set(grades))
	# the policy gives Associates no four-wheeler rate: that gap is the policy's, not a missing row
	by_design = {(g, v) for g in GRADES for v in engine.VEHICLES} - {
		(g, v) for g, v, *_r in policy_data.CONVEYANCE
	}
	items = []
	for grade in grades:
		missing = [
			_("{0} conveyance rate").format(_(v))
			for v in engine.VEHICLES
			if (grade, v) not in t.conveyance and (grade, v) not in by_design
		]
		for table, label in ((t.da, "daily allowance"), (t.hotel, "hotel limit")):
			missing += [
				_("{0} for category {1}").format(_(label), c)
				for c in policy_data.CITY_CATEGORIES
				if (grade, c) not in table
			]
		if not any(g == grade for g, _mode in t.fares):
			missing.append(_("fare entitlement"))
		if missing:
			items.append(_item(grade, ", ".join(missing)))
	return _check(
		"rates",
		"Missing rate rows",
		items,
		"Add the missing rows in Future HR Settings > Travel Rates & Limits (Apply Travel Defaults fills "
		"the policy's own rows). A line with no rate needs a policy exception.",
		bad=WARN,
	)


def _matrix() -> dict:
	from future.hr.travel.routing import matrix

	table = matrix()
	items = [_item(_(n), _("no approval level")) for n in NATURES if not table.get(n)]
	return _check(
		"matrix",
		"Approval matrix natures without a level",
		items,
		"Add at least one level for each nature in Future HR Settings > Travel Approval Matrix (Apply "
		"Travel Defaults seeds the policy's levels).",
	)


# -- 6. travel Expense Claim Types and their accounts --------------------------------------------------------


def _claim_types(site) -> dict:
	types = frappe.get_all(
		"Expense Claim Type",
		filters={"custom_travel_item": ("is", "set")},
		fields=["name", "custom_travel_item"],
		order_by="name asc",
	)
	items = [
		_item(item, _("no Expense Claim Type is marked with this travel item"))
		for item in CLAIM_TYPES
		if not any(t.custom_travel_item == item for t in types)
	]
	accounts = {
		(a.parent, a.company)
		for a in frappe.get_all(
			"Expense Claim Account",
			filters={
				"parenttype": "Expense Claim Type",
				"parent": ("in", [t.name for t in types] or [""]),
				"default_account": ("is", "set"),
			},
			fields=["parent", "company"],
		)
	}
	companies = site.companies or frappe.get_all("Company", pluck="name", order_by="name asc")
	for t in types:
		missing = [c for c in companies if (t.name, c) not in accounts]
		if missing:
			items.append(_item(t.name, _("no default account for {0}").format(", ".join(missing))))
	return _check(
		"claim_types",
		"Travel Expense Claim Types",
		items,
		"Mark one Expense Claim Type per travel item (Travel Item field) and set its default account for "
		"each company in the type's Accounts table.",
	)


# -- 7. Travel Request permissions and the Employee Advance account --------------------------------------


def _roles_with(doctype: str, right: str) -> set[str]:
	"""Roles holding `right` at level 0 on `doctype` (Custom DocPerm when the doctype has any, else DocPerm,
	as frappe reads them)."""
	source = "Custom DocPerm" if frappe.db.exists("Custom DocPerm", {"parent": doctype}) else "DocPerm"
	return set(frappe.get_all(source, filters={"parent": doctype, "permlevel": 0, right: 1}, pluck="role"))


def _travel_request_permissions() -> dict:
	readers, creators = _roles_with("Travel Request", "read"), _roles_with("Travel Request", "create")
	items = []
	no_hr_read = "HR Manager" not in readers
	if no_hr_read:
		items.append(
			_item(_("HR Manager"), _("no read permission on Travel Request (needed to decide on behalf)"))
		)
	if not creators.intersection(EMPLOYEE_ROLES):
		items.append(
			_item(
				_("Employee"), _("no create permission on Travel Request (the Desk form; the app files it)")
			)
		)
	return _check(
		"travel_request_permissions",
		"Travel Request permissions",
		items,
		"In Role Permissions Manager give HR Manager read on Travel Request; give Employee (or Employee Self "
		"Service) create if employees file requests in the Desk.",
		status=ERROR if no_hr_read else None,
		bad=WARN,
	)


def _advance_accounts(site) -> dict:
	items = []
	for company in site.companies:
		if frappe.db.get_value("Company", company, "default_employee_advance_account"):
			continue
		without = [e.name for e in site.employees if e.company == company and not e.employee_advance_account]
		if without:
			items.append(
				_item(
					company,
					_("no default Employee Advance account, and {0} employees have none of their own").format(
						len(without)
					),
				)
			)
	return _check(
		"advance_accounts",
		"Employee Advance account",
		items,
		"Set the Default Employee Advance Account on the Company (or on each employee). Without it an "
		"approved request's advance stays a draft with a note for Accounts.",
		bad=WARN,
	)


# -- 8. Holiday Lists for the settlement working days -------------------------------------------------------


def _holiday_lists(site) -> dict:
	assigned = get_holiday_list_assignments([e.name for e in site.employees] + site.companies)
	items = [
		_item(f"{e.name}: {e.employee_name}", _("no Holiday List assigned (to the employee or the company)"))
		for e in site.employees
		if not assigned.get(e.name) and not assigned.get(e.company)
	]
	return _check(
		"holiday_lists",
		"Holiday List for settlement working days",
		items,
		"Assign a Holiday List to the company or the employee (Holiday List Assignment). Without one the "
		"settlement days count Monday to Friday.",
		bad=WARN,
	)


# -- 9. upload limits ---------------------------------------------------------------------------------------


def _upload_limits() -> dict:
	from frappe.core.api.file import get_max_file_size

	request_limit = cint(frappe.conf.get("max_file_size")) or REQUEST_LIMIT_DEFAULT
	file_limit = get_max_file_size()
	odometer = odometer_max_bytes()
	items = [
		_item(_("Request size (site config max_file_size)"), _("{0} MB").format(f"{request_limit / MB:g}")),
		_item(_("File size (System Settings)"), _("{0} MB").format(f"{file_limit / MB:g}")),
		_item(_("Odometer photo limit (Future HR Settings)"), _("{0} MB").format(f"{odometer / MB:g}")),
	]
	low = request_limit < REQUEST_LIMIT_DEFAULT or file_limit < odometer
	return _check(
		"upload_limits",
		"Upload limits",
		items,
		"Keep the site's max_file_size at 25 MB or more (a claim's photos come in one upload), and the "
		"System Settings file size at least the odometer photo limit.",
		status=WARN if low else OK,
	)


# -- 10. open requests stuck with a disabled approver ----------------------------------------------------


def _stuck_approvals() -> dict:
	rows = []
	for doctype, filters in (
		("Expense Claim", {"docstatus": 0, "approval_status": "Draft"}),
		("Travel Request", {"docstatus": 0, chain.CLR_REJECTED_FIELD: 0}),
	):
		meta = frappe.get_meta(doctype)
		if not (meta.has_field(chain.LEVELS_FIELD) and meta.has_field(chain.LEVEL_FIELD)):
			continue
		for row in frappe.get_all(
			doctype,
			filters={**filters, chain.LEVEL_FIELD: (">", 0), chain.LEVELS_FIELD: ("is", "set")},
			fields=["name", chain.LEVEL_FIELD, chain.LEVELS_FIELD],
			order_by="creation asc",
		):
			levels = chain.parse_levels(row.get(chain.LEVELS_FIELD)) or []
			ahead = levels[max(cint(row.get(chain.LEVEL_FIELD)), 1) - 1 :]
			rows.append((doctype, row.name, ahead))
	users = {user for _d, _n, ahead in rows for user, _label in ahead}
	enabled = set(
		frappe.get_all("User", filters={"name": ("in", list(users) or [""]), "enabled": 1}, pluck="name")
	)
	items = []
	for doctype, name, ahead in rows:
		off = [f"{_(label)} {user}" for user, label in ahead if user not in enabled]
		if off:
			items.append(_item(f"{_(doctype)} {name}", _("disabled approver: {0}").format(", ".join(off))))
	return _check(
		"stuck_approvals",
		"Open requests waiting on a disabled approver",
		items,
		"An HR Manager decides these on the approver's behalf (Approve button). Then set an enabled user "
		"for that level (settings, department or Reports To) so new requests route to them.",
	)
