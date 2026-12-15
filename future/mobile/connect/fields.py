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
			"fieldname": "custom_hr_admin",
			"label": "HR Admin (Approval Level 1)",
			"fieldtype": "Link",
			"options": "User",
			"insert_after": "reports_to",
		},
		{
			"fieldname": "custom_team_lead",
			"label": "Team Lead (Approval Level 2)",
			"fieldtype": "Link",
			"options": "User",
			"insert_after": "custom_hr_admin",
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
		}
	],
	"Expense Claim": _chain_fields("expense_approver"),
	"Attendance Request": _chain_fields("explanation", with_approver=True),
	"Compensatory Leave Request": _chain_fields("reason", with_approver=True, with_rejected=True),
}


def ensure_connect_fields():
	"""Idempotent: creates the fields, or updates them in place if they exist."""
	create_custom_fields(CONNECT_FIELDS, update=True)
