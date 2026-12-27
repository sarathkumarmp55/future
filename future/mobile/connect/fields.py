"""Custom Fields for Future Connect's approval chain (connect.chain); site data, created on
after_install / after_migrate (hooks._MOBILE_SETUP)."""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def _chain_fields(insert_after: str, with_approver: bool = False, with_rejected: bool = False) -> list[dict]:
	fields = []
	if with_approver:
		# HRMS gives these doctypes no approver: the chain's current level (connect.chain).
		fields.append(
			{
				"fieldname": "custom_current_approver",
				"label": "Current Approver",
				"fieldtype": "Link",
				"options": "User",
				"read_only": 1,
				"no_copy": 1,
				"insert_after": insert_after,
			}
		)
		insert_after = "custom_current_approver"
	fields += [
		{
			"fieldname": "custom_approval_level",
			"label": "Approval Level",
			"fieldtype": "Int",
			"read_only": 1,
			"no_copy": 1,
			"insert_after": insert_after,
		},
		{
			"fieldname": "custom_approval_trail",
			"label": "Approval Trail",
			"fieldtype": "Small Text",
			"read_only": 1,
			"no_copy": 1,
			"print_hide": 1,
			"insert_after": "custom_approval_level",
		},
	]
	if with_rejected:
		fields.append(
			{
				"fieldname": "custom_rejected",
				"label": "Rejected",
				"fieldtype": "Check",
				"read_only": 1,
				"no_copy": 1,
				"insert_after": "custom_approval_trail",
			}
		)
	return fields


def _rule(fieldname, label, fieldtype, insert_after, description, **kw) -> dict:
	return {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": fieldtype,
		"insert_after": insert_after,
		"description": description,
		**kw,
	}


# Leave policy rules, per Leave Type (connect.leave_rules). Every one is optional: blank or 0 = no rule.
LEAVE_TYPE_RULE_FIELDS = [
	{
		"fieldname": "custom_future_leave_rules",
		"label": "Future Leave Rules",
		"fieldtype": "Section Break",
		"collapsible": 1,
		"insert_after": "applicable_after",
		"description": "Checked when an employee applies (Desk and the apps). Blank or 0 = no rule.",
	},
	_rule(
		"custom_allowed_gender",
		"Allowed Gender",
		"Link",
		"custom_future_leave_rules",
		"Only employees of this gender may take this leave.",
		options="Gender",
	),
	_rule(
		"custom_permanent_only",
		"Permanent Employees Only",
		"Check",
		"custom_allowed_gender",
		"Who counts as permanent is set in Future Connect Settings (Permanent Employee Rule).",
	),
	_rule(
		"custom_min_service_months",
		"Minimum Service (Months)",
		"Int",
		"custom_permanent_only",
		"Months of service from the date of joining before the leave can start.",
	),
	_rule(
		"custom_allowed_in_notice",
		"Allowed in Notice Period",
		"Check",
		"custom_min_service_months",
		"Once any leave type has this ticked, employees serving notice may take only the leave types "
		"that have it ticked.",
	),
	_rule(
		"custom_attachment_over_days",
		"Attachment Needed Above (Days)",
		"Float",
		"custom_allowed_in_notice",
		"An application longer than this many days needs a supporting document.",
	),
	_rule(
		"custom_no_club_except",
		"Cannot Be Next To Other Leave Except",
		"Small Text",
		"custom_attachment_over_days",
		"Leave types (comma separated) that may be taken next to this one; any other leave on the "
		"working day before or after is refused. Blank = no rule.",
	),
	{
		"fieldname": "custom_leave_rules_col_1",
		"fieldtype": "Column Break",
		"insert_after": "custom_no_club_except",
	},
	_rule(
		"custom_min_days_per_application",
		"Min Days per Application",
		"Float",
		"custom_leave_rules_col_1",
		"",
	),
	_rule(
		"custom_max_days_per_application",
		"Max Days per Application",
		"Float",
		"custom_min_days_per_application",
		"",
	),
	_rule(
		"custom_max_days_per_month",
		"Max Days per Month",
		"Float",
		"custom_max_days_per_application",
		"Days taken in one calendar month.",
	),
	_rule(
		"custom_max_days_per_year",
		"Max Days per Year",
		"Float",
		"custom_max_days_per_month",
		"Days taken in one leave year (January to December).",
	),
	_rule(
		"custom_max_applications_per_service",
		"Max Times in Service",
		"Int",
		"custom_max_days_per_year",
		"How many times this leave can be taken in the whole service.",
	),
	{
		"fieldname": "custom_leave_rules_col_2",
		"fieldtype": "Column Break",
		"insert_after": "custom_max_applications_per_service",
	},
	_rule(
		"custom_max_days_per_event",
		"Max Days per Event",
		"Float",
		"custom_leave_rules_col_2",
		"Days for one life event (childbirth, bereavement), counted over the event window.",
	),
	_rule(
		"custom_event_window_days",
		"Event Window (Days)",
		"Int",
		"custom_max_days_per_event",
		"Leave starting within this many days of the event's first leave belongs to the same event.",
	),
	_rule(
		"custom_min_notice_days",
		"Apply at Least (Days Before)",
		"Int",
		"custom_event_window_days",
		"Days between applying and the first day of leave.",
	),
	_rule(
		"custom_backdate_limit_days",
		"Apply Within (Days After)",
		"Int",
		"custom_min_notice_days",
		"A leave already started must be applied for within this many days of its first day.",
	),
]


CONNECT_FIELDS = {
	"Department": [
		{
			"fieldname": "custom_hod",
			"label": "HOD",
			"fieldtype": "Link",
			"options": "Employee",
			"insert_after": "parent_department",
		},
	],
	"Employee": [
		{
			# Per employee: one department (Academics) has many HODs (future.hr.hod).
			"fieldname": "custom_hod",
			"label": "HOD",
			"fieldtype": "Link",
			"options": "Employee",
			"insert_after": "reports_to",
		},
		# The approval chain (connect.chain): levels 1 to 4, then the Reporting Manager. Empty levels
		# are skipped; a level whose employee has no login is skipped until they get one.
		*[
			{
				"fieldname": f"custom_approval_level_{n}",
				"label": f"Approval Level {n}",
				"fieldtype": "Link",
				"options": "Employee",
				"insert_after": "custom_hod" if n == 1 else f"custom_approval_level_{n - 1}",
				"description": "Approves leave, regularisation and comp-off before the Reporting Manager."
				if n == 1
				else None,
			}
			for n in range(1, 5)
		],
		{
			"fieldname": "custom_division",
			"label": "Division",
			"fieldtype": "Link",
			"options": "Employee Division",
			"insert_after": "department",
		},
		{
			"fieldname": "custom_function",
			"label": "Function",
			"fieldtype": "Link",
			"options": "Employee Function",
			"insert_after": "custom_division",
		},
		{
			"fieldname": "custom_programme",
			"label": "Programme",
			"fieldtype": "Link",
			"options": "Employee Programme",
			"insert_after": "custom_function",
		},
	],
	"Leave Application": _chain_fields("leave_approver_name")
	+ [
		{
			# Parts of one month-crossing CL/SL request share a group id (api.v1.leave.apply).
			"fieldname": "custom_split_group",
			"label": "Split Group",
			"fieldtype": "Data",
			"read_only": 1,
			"no_copy": 1,
			"insert_after": "custom_approval_trail",
		},
		{
			# Leave Type rule "Attachment Needed Above (Days)" (connect.leave_rules).
			"fieldname": "custom_supporting_document",
			"label": "Supporting Document",
			"fieldtype": "Attach",
			"insert_after": "description",
		},
	],
	"Leave Type": LEAVE_TYPE_RULE_FIELDS,
	"Expense Claim": _chain_fields("expense_approver"),
	"Attendance Request": _chain_fields("explanation", with_approver=True),
	"Compensatory Leave Request": _chain_fields("reason", with_approver=True, with_rejected=True),
}


def ensure_connect_fields():
	"""Idempotent: creates the fields, or updates them in place if they exist."""
	create_custom_fields(CONNECT_FIELDS, update=True)
