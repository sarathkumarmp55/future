"""Employee Access settings (Future HR Settings > Employee Access): the switch, the unrestricted roles, the
per-doctype rules, the report rules and the profile edit lists, read once per request.

A user is restricted only while the switch is on, and only when they are neither Administrator nor
Guest and hold none of the unrestricted roles. Everything else in future.hr.access starts from here."""

import frappe

SETTINGS = "Future HR Settings"
CACHE_KEY = "employee_access_settings"
SCOPE_CACHE_KEY = "employee_access_scope"
NEVER_RESTRICTED = ("Administrator", "Guest")

# ruling F-4: Accounts pay expense claims and advances (seeded only where the role exists)
DEFAULT_UNRESTRICTED_ROLES = ("System Manager", "HR Manager", "HR User", "Accounts User", "Accounts Manager")

# its employee comes from Employee.holiday_list / assignments, not a field on the list
DERIVED_EMPLOYEE_DOCTYPE = "Holiday List"
RULE_FLAGS = ("own_create", "own_write", "own_submit", "own_cancel", "team_read")
# (ref_doctype, employee_field, own_create, own_write, own_submit, own_cancel, team_read, approver_field)
# design §5 with the §13 approver fields; Holiday List's employee is derived, so it has no field
DEFAULT_RULES = (
	("Employee", "name", 0, 1, 0, 0, 0, ""),
	("Attendance", "employee", 0, 0, 0, 0, 1, ""),
	("Attendance Request", "employee", 1, 1, 1, 1, 1, "custom_current_approver"),
	("Compensatory Leave Request", "employee", 1, 1, 1, 1, 1, "custom_current_approver"),
	("Employee Checkin", "employee", 1, 0, 0, 0, 1, ""),
	("Shift Request", "employee", 1, 1, 0, 0, 1, "approver"),
	("Leave Application", "employee", 1, 1, 0, 0, 1, "leave_approver"),
	("Holiday List", "", 0, 0, 0, 0, 1, ""),
	# ruling F-1: today's rights; Future Connect's expense and advance create and withdraw need them
	("Expense Claim", "employee", 1, 1, 0, 0, 0, "expense_approver"),
	("Employee Advance", "employee", 1, 1, 0, 0, 0, "expense_approver"),
	("Salary Structure Assignment", "employee", 0, 0, 0, 0, 0, ""),
	("Employee Tax Exemption Declaration", "employee", 1, 1, 1, 0, 0, ""),
	("Employee Tax Exemption Proof Submission", "employee", 1, 1, 1, 0, 0, ""),
	("Appraisal", "employee", 0, 0, 0, 0, 0, ""),
)
# ruling F-2: Employee-linked doctypes outside the HRMS app (or with another employee field) that the
# employees use; seeded only where the doctype has the field as a Link to Employee, and added to a table
# seeded before them by ensure_default_rules (after_migrate)
EMPLOYEE_LINKED_RULES = (
	("Employee Grievance", "raised_by", 1, 1, 0, 0, 0, ""),
	("Timesheet", "employee", 1, 1, 0, 0, 1, ""),
	("Call Log", "call_received_by", 0, 0, 0, 0, 0, ""),
)
# governed by their own module hooks (Salary Slip isolation, Performance, Goals, Resignation, Tenure,
# Referral)
HANDLED_ELSEWHERE = (
	"Salary Slip",
	"Performance Appraisal",
	"Goal",
	"Goal Update",
	"Goal Assignment",
	"Resignation",
	"Tenure Review",
	"Employee Referral",
)
# (report, employee_filter, team_allowed, refused); Income Tax Deductions has no employee filter (§13)
DEFAULT_REPORTS = (
	("Monthly Attendance Sheet", "employee", 1, 0),
	("Shift Attendance", "employee", 1, 0),
	("Employee Leave Balance", "employee", 1, 0),
	("Employee Leave Balance Summary", "employee", 1, 0),
	("Leave Ledger", "employee", 1, 0),
	("Employee CTC Break-up", "employee", 0, 0),
	("Income Tax Computation", "employee", 0, 0),
	("Income Tax Deductions", "", 0, 1),
)
# design §7, until the client sends its list
DEFAULT_SELF_EDIT_FIELDS = (
	"cell_number",
	"personal_email",
	"current_address",
	"current_accommodation_type",
	"person_to_be_contacted",
	"emergency_phone_number",
	"relation",
	"image",
)
# design §7: never requestable (bank details stay requestable)
DEFAULT_PROFILE_REQUEST_BLOCKLIST = (
	"status",
	"company",
	"department",
	"designation",
	"reports_to",
	"leave_approver",
	"user_id",
	"date_of_joining",
	"employment_type",
	"employee_number",
	"custom_payroll_group",
	"custom_old_employee_code",
	# ruling T5-c: routing, access, roster, exit and pay fields stay with HR (the client may relax)
	"custom_hod",
	"custom_approval_level_1",
	"custom_approval_level_2",
	"custom_approval_level_3",
	"custom_approval_level_4",
	"expense_approver",
	"shift_request_approver",
	"create_user_permission",
	"holiday_list",
	"default_shift",
	"relieving_date",
	"ctc",
	"custom_monthly_gross",
	"custom_salary_band",
	"payroll_cost_center",
)


def _lines(value: str | None) -> list[str]:
	"""One fieldname per line, stripped and lowercased (fieldnames are lowercase)."""
	return [line.strip().lower() for line in (value or "").splitlines() if line.strip()]


def unknown_employee_fields(value: str | None) -> list[str]:
	"""The lines of a fieldname list that are not Employee fields."""
	meta = frappe.get_meta("Employee")
	return [field for field in _lines(value) if not meta.has_field(field)]


def _row(row) -> frappe._dict:
	return frappe._dict(row.as_dict(no_default_fields=True))


def access_settings() -> frappe._dict:
	"""The Employee Access settings, read once per request (frappe.local is fresh on every request)."""
	cached = getattr(frappe.local, CACHE_KEY, None)
	if cached is not None:
		return cached
	doc = frappe.get_cached_doc(SETTINGS)
	roles = {row.role for row in doc.get("access_unrestricted_roles") or [] if row.role}
	conf = frappe._dict(
		enabled=bool(doc.get("employee_access_enabled")),
		# an emptied table must never put HR under the rules: fall back to the defaults
		unrestricted_roles=roles or set(DEFAULT_UNRESTRICTED_ROLES),
		rules={row.ref_doctype: _row(row) for row in doc.get("access_rules") or [] if row.ref_doctype},
		reports={row.report: _row(row) for row in doc.get("access_reports") or [] if row.report},
		self_edit_fields=_lines(doc.get("employee_self_edit_fields")),
		profile_request_blocklist=_lines(doc.get("profile_request_blocklist")),
	)
	setattr(frappe.local, CACHE_KEY, conf)
	return conf


def clear_cache() -> None:
	"""Forget the settings and scope read in this request (tests, and a settings save)."""
	for key in (CACHE_KEY, SCOPE_CACHE_KEY):
		if hasattr(frappe.local, key):
			delattr(frappe.local, key)
	frappe.clear_document_cache(SETTINGS, SETTINGS)


def is_restricted(user: str, ignore_switch: bool = False) -> bool:
	"""ignore_switch: whether the rules would restrict the user with the switch on (Restore runs either way)."""
	if not user or user in NEVER_RESTRICTED:
		return False
	conf = access_settings()
	if not conf.enabled and not ignore_switch:
		return False
	return not conf.unrestricted_roles.intersection(frappe.get_roles(user))


def rule_for(doctype: str) -> frappe._dict | None:
	return access_settings().rules.get(doctype)


def report_rule(report: str) -> frappe._dict | None:
	return access_settings().reports.get(report)


def seed_defaults() -> None:
	"""after_migrate: fill each Employee Access table and text field with the defaults, only while it is
	empty (HR's edits are never overwritten). Rows naming a DocType or Report the site lacks are skipped,
	and an employee or approver field the DocType lacks is left blank. Doctypes and reports added to the
	defaults after the first seed are not seeded automatically (HR adds them), except the
	EMPLOYEE_LINKED_RULES rows (ensure_default_rules). Seeds settings only: no DocPerm, Report role or
	User Permission changes here."""
	seeded = _seed_table(
		"Employee Access Role",
		"access_unrestricted_roles",
		[{"role": role} for role in DEFAULT_UNRESTRICTED_ROLES if frappe.db.exists("Role", role)],
	)
	rules = [_rule(doctype, field, flags, approver) for doctype, field, *flags, approver in DEFAULT_RULES]
	rules += _employee_linked_rules()
	rules += [
		{"ref_doctype": doctype, "employee_field": "employee", "handled_elsewhere": 1}
		for doctype in HANDLED_ELSEWHERE
	]
	seeded |= _seed_table(
		"Employee Access Rule",
		"access_rules",
		[_blank_missing_fields(row) for row in rules if frappe.db.exists("DocType", row["ref_doctype"])],
	)
	seeded |= _seed_table(
		"Employee Access Report",
		"access_reports",
		[
			{"report": report, "employee_filter": field, "team_allowed": team, "refused": refused}
			for report, field, team, refused in DEFAULT_REPORTS
			if frappe.db.exists("Report", report)
		],
	)
	for fieldname, values in (
		("employee_self_edit_fields", DEFAULT_SELF_EDIT_FIELDS),
		("profile_request_blocklist", DEFAULT_PROFILE_REQUEST_BLOCKLIST),
	):
		if not (frappe.db.get_single_value(SETTINGS, fieldname) or "").strip():
			employee = frappe.get_meta("Employee")
			existing = [field for field in values if employee.has_field(field)]
			frappe.db.set_single_value(SETTINGS, fieldname, "\n".join(existing))
			seeded = True
	if seeded:
		clear_cache()


def _rule(doctype: str, field: str, flags, approver: str) -> dict:
	return {
		"ref_doctype": doctype,
		"employee_field": field,
		**dict(zip(RULE_FLAGS, flags, strict=True)),
		"approver_field": approver,
		"handled_elsewhere": 0,
	}


def _employee_linked_rules() -> list[dict]:
	"""The EMPLOYEE_LINKED_RULES rows whose doctype exists with the field as a Link to Employee."""
	rows = []
	for doctype, field, *flags, approver in EMPLOYEE_LINKED_RULES:
		if not frappe.db.exists("DocType", doctype):
			continue
		df = frappe.get_meta(doctype).get_field(field)
		if df and df.fieldtype == "Link" and df.options == "Employee":
			rows.append(_rule(doctype, field, flags, approver))
	return rows


def ensure_default_rules() -> None:
	"""after_migrate, idempotent: add the EMPLOYEE_LINKED_RULES rows to a rule table that lacks them (a
	table seeded before they were defaults). A doctype already in the table, edited or not, is left as
	it is; an empty table is seed_defaults' to fill."""
	filters = {"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": "access_rules"}
	present = set(frappe.get_all("Employee Access Rule", filters=filters, pluck="ref_doctype"))
	if not present:
		return
	missing = [row for row in _employee_linked_rules() if row["ref_doctype"] not in present]
	if not missing:
		return
	last = max(frappe.get_all("Employee Access Rule", filters=filters, pluck="idx") or [0])
	for idx, row in enumerate(missing, start=last + 1):
		frappe.get_doc({"doctype": "Employee Access Rule", **filters, "idx": idx, **row}).db_insert()
	clear_cache()


def missing_rule_fields(row) -> list[str]:
	"""The rule's employee_field / approver_field values its ref_doctype lacks ("name", blank values and
	Holiday List, whose employee is derived, always pass)."""
	doctype = row.get("ref_doctype")
	if not doctype or doctype == DERIVED_EMPLOYEE_DOCTYPE:
		return []
	meta = frappe.get_meta(doctype)
	return [
		key
		for key in ("employee_field", "approver_field")
		if (value := (row.get(key) or "").strip()) and value != "name" and not meta.has_field(value)
	]


def _blank_missing_fields(row: dict) -> dict:
	for key in missing_rule_fields(row):
		row[key] = ""
	return row


def _seed_table(child: str, parentfield: str, rows: list[dict]) -> bool:
	if frappe.db.exists(child, {"parent": SETTINGS, "parenttype": SETTINGS, "parentfield": parentfield}):
		return False
	for idx, row in enumerate(rows, start=1):
		frappe.get_doc(
			{
				"doctype": child,
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": parentfield,
				"idx": idx,
				**row,
			}
		).db_insert()
	return bool(rows)
