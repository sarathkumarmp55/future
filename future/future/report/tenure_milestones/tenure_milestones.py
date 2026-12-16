"""Tenure Milestones: every probation, trainee and contract milestone that applies, with its review.

One row per employee per milestone from policy.milestones(), plus each employee's latest Closed review
per type (its outcome shows in Review Status, never as "Past due")."""

import frappe
from frappe import _
from frappe.utils import date_diff, getdate, today

from future.hr.resignation import policy as resignation_policy
from future.hr.tenure import policy

PAST_DUE = "Past due – no review"
NO_TRAINEE_PERIOD = "Trainee period not set"
# recommenders() reasons that leave hod_user empty on purpose (the same person already recommends)
HOD_NOT_NEEDED = {"Employee is their own HOD", "HOD is the same as the reporting manager"}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	frappe.has_permission("Tenure Review", "report", throw=True)
	conf = policy.settings()
	data = []
	for emp in _employees(filters, conf):
		data.extend(_rows(emp, filters))
	data.sort(key=lambda r: (r["milestone_date"] or getdate("9999-12-31"), r["employee"]))
	if filters.get("only_flagged"):
		data = [r for r in data if r["flags"]]
	return _columns(), data, _message(conf)


def _message(conf) -> str | None:
	missing = []
	if not conf.probation_types:
		missing.append(_("Probation Employment Types"))
	if not conf.trainee_types:
		missing.append(_("Trainee Employment Types"))
	if not missing:
		return None
	return _("{0} not set in Future HR Settings: those milestones are not listed.").format(
		_(" and ").join(missing)
	)


def _employees(filters, conf) -> list[frappe._dict]:
	fields = [
		"name",
		"employee_name",
		"department",
		"employment_type",
		"date_of_joining",
		"final_confirmation_date",
		"contract_end_date",
		"custom_trainee_period_months",
	]
	where = {"status": "Active"}
	if filters.get("department"):
		where["department"] = filters.department
	return frappe.get_all("Employee", where, fields, order_by="name")


def _rows(emp, filters) -> list[dict]:
	wanted = filters.get("review_type")
	rows = []
	due = [m for m in policy.milestones(emp.name) if not wanted or m.review_type == wanted]
	if due:
		rm_user, hod_user, reasons = resignation_policy.recommenders(emp.name)
	for m in due:
		review = _review_for(emp.name, m.review_type, m.milestone_date)
		flags = []
		if not review and m.milestone_date < getdate(today()):
			flags.append(PAST_DUE)
		if m.review_type == "Trainee" and not emp.custom_trainee_period_months:
			flags.append(NO_TRAINEE_PERIOD)
		if not rm_user:
			flags.append("No RM")
		# no HOD user for any reason but the two where the HOD's step is simply not needed
		if not hod_user and not set(reasons) & HOD_NOT_NEEDED:
			flags.append("No HOD")
		rows.append(
			_row(
				emp,
				m.review_type,
				m.milestone_date,
				review.name if review else None,
				_(review.status) if review else _("No review"),
				flags,
				date_diff(m.milestone_date, today()),
			)
		)
	for review_type in ("Probation", "Trainee", "Contract"):
		if wanted and review_type != wanted:
			continue
		closed = frappe.get_all(
			"Tenure Review",
			{"employee": emp.name, "review_type": review_type, "status": "Closed"},
			["name", "decision", "milestone_date"],
			order_by="milestone_date desc, creation desc",
			limit=1,
		)
		if closed and not any(r["review"] == closed[0].name for r in rows):
			c = closed[0]
			rows.append(
				_row(
					emp,
					review_type,
					c.milestone_date,
					c.name,
					_("Closed: {0}").format(_(c.decision)),
					[],
					None,
				)
			)
	return rows


def _review_for(employee, review_type, milestone_date):
	rows = frappe.get_all(
		"Tenure Review",
		{
			"employee": employee,
			"review_type": review_type,
			"milestone_date": milestone_date,
			"status": ("!=", "Cancelled"),
		},
		["name", "status"],
		limit=1,
	)
	return rows[0] if rows else None


def _row(emp, review_type, milestone_date, review, status, flags, days_left) -> dict:
	return {
		"employee": emp.name,
		"employee_name": emp.employee_name,
		"department": emp.department,
		"employment_type": emp.employment_type,
		"date_of_joining": emp.date_of_joining,
		"review_type": review_type,
		"milestone_date": getdate(milestone_date),
		"days_left": days_left,
		"confirmation_date": emp.final_confirmation_date,
		"review": review,
		"review_status": status,
		"flags": ", ".join(_(f) for f in flags),
	}


def _columns() -> list[dict]:
	def col(fieldname, label, fieldtype="Data", options=None, width=120):
		return {
			"fieldname": fieldname,
			"label": _(label),
			"fieldtype": fieldtype,
			"options": options,
			"width": width,
		}

	return [
		col("employee", "Employee", "Link", "Employee"),
		col("employee_name", "Employee Name", width=160),
		col("department", "Department", "Link", "Department", 160),
		col("employment_type", "Employment Type", "Link", "Employment Type"),
		col("date_of_joining", "Date of Joining", "Date"),
		col("review_type", "Review Type"),
		col("milestone_date", "Milestone Date", "Date"),
		col("days_left", "Days Left", "Int", width=90),
		col("confirmation_date", "Confirmation Date", "Date"),
		col("review", "Review", "Link", "Tenure Review", 140),
		col("review_status", "Review Status", width=170),
		col("flags", "Flags", width=260),
	]
