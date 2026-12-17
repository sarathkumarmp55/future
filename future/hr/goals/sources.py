"""Goals filled from ERP: "Admissions" and "Fee Revenue" (spec §6.2).

- Admissions: submitted, approved Payment Approval Logs for a new admission (not from_student_service),
  counted by approval date within the goal's start..end and credited to the Lead Owner at approval.
  The log carries both since Task 4 (credited_to, approved_on); an older log falls back to its lead's
  current lead_owner and its own date.
- Fee Revenue: grand_total of the submitted Sales Invoices made from those logs
  (custom_payment_approval_log), less their submitted returns.

A goal's figure is written as custom_achieved_value and saved (on_goal_validate recomputes progress and
status), always with ignore_permissions: an employee may refresh an assigned goal they cannot write.
"""

import frappe
from frappe import _
from frappe.utils import flt

from future.hr.goals import policy
from future.hr.goals.permissions import goal_has_permission
from future.hr.performance.policy import require_enabled

ADMISSIONS = "Admissions"
FEE_REVENUE = "Fee Revenue"
AUTO = (ADMISSIONS, FEE_REVENUE)
FEATURE = "goals"


def admission_logs(user: str, start, end) -> list[str]:
	"""The approved new-admission logs credited to [user] with an approval date in start..end."""
	if not user or not start or not end:
		return []
	return frappe.db.sql_list(
		"""
		select pal.name
		from `tabPayment Approval Log` pal
		left join `tabLead` lead on lead.name = pal.lead_reference
		where pal.docstatus = 1
			and pal.payment_status = 'Approved'
			and ifnull(pal.from_student_service, 0) = 0
			and coalesce(nullif(pal.credited_to, ''), lead.lead_owner) = %(user)s
			and coalesce(pal.approved_on, pal.date) between %(start)s and %(end)s
		order by coalesce(pal.approved_on, pal.date), pal.name
		""",
		{"user": user, "start": start, "end": end},
	)


def revenue(logs: list[str]) -> tuple[float, list[str]]:
	"""Sum of the submitted invoices from [logs] less their submitted returns, and those invoices."""
	if not logs:
		return 0.0, []
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "is_return": 0, "custom_payment_approval_log": ("in", logs)},
		fields=["name", "grand_total"],
		order_by="posting_date, name",
	)
	if not invoices:
		return 0.0, []
	returns = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "is_return": 1, "return_against": ("in", [i.name for i in invoices])},
		fields=["name", "grand_total"],
		order_by="posting_date, name",
	)
	# a return's grand_total is negative
	amount = sum(flt(i.grand_total) for i in invoices) - sum(abs(flt(r.grand_total)) for r in returns)
	return flt(amount, 2), [i.name for i in invoices] + [r.name for r in returns]


def calculate(doc) -> dict:
	"""The goal's figure from ERP: {"value", "count", "logs", "invoices"}; nothing is written."""
	if doc.custom_source not in AUTO:
		frappe.throw(_("Goal {0} is not calculated automatically.").format(doc.name))
	user = frappe.db.get_value("Employee", doc.employee, "user_id")
	logs = admission_logs(user, doc.start_date, doc.end_date)
	amount, invoices = revenue(logs)
	value = len(logs) if doc.custom_source == ADMISSIONS else amount
	return {"value": value, "count": len(logs), "logs": logs, "invoices": invoices}


def update_goal(doc) -> dict:
	"""Calculate and store the figure on an open goal (a closed goal keeps its final figure)."""
	result = calculate(doc)
	if doc.status not in policy.CLOSED and flt(doc.custom_achieved_value) != flt(result["value"]):
		doc.custom_achieved_value = result["value"]
		doc.save(ignore_permissions=True)
	return result


@frappe.whitelist(methods=["POST"])
def refresh(goal: str) -> dict:
	"""The goal's "Refresh": anyone who may read the goal."""
	return update_goal(_readable(goal))


@frappe.whitelist()
def trace(goal: str) -> dict:
	"""What the goal's figure is calculated from, for the Desk "Calculated from" dialog."""
	doc = _readable(goal)
	result = calculate(doc)
	logs = frappe.get_all(
		"Payment Approval Log",
		filters={"name": ("in", result["logs"] or [""])},
		fields=["name", "student_name", "lead_reference", "credited_to", "approved_on", "date"],
	)
	order = {name: i for i, name in enumerate(result["logs"])}
	logs.sort(key=lambda r: order[r.name])
	for row in logs:
		row.approved_on = row.approved_on or row.pop("date")
		row.pop("date", None)
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"name": ("in", result["invoices"] or [""])},
		fields=["name", "posting_date", "customer_name", "grand_total", "is_return", "return_against"],
		order_by="posting_date, name",
	)
	return {
		"goal": doc.name,
		"source": doc.custom_source,
		"value": result["value"],
		"logs": logs,
		"invoices": invoices,
	}


def _readable(goal: str):
	require_enabled(FEATURE)
	doc = frappe.get_doc("Goal", goal)
	# the goals read rule (own, RM, HOD over the department, HR / management) on top of the role's read
	# right; not Desk User Permissions, which HRMS sets to the user's own Employee and its reports_to
	# subtree and so would hide a department's goals from its HOD
	if not (frappe.has_permission("Goal", "read") and goal_has_permission(doc, "read")):
		frappe.throw(_("You cannot see this goal."), frappe.PermissionError)
	return doc
