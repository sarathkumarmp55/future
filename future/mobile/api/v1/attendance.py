"""The session employee's attendance: the month calendar, and Attendance Requests."""

import re

import frappe
from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee
from frappe import _
from frappe.utils import add_days, add_months, cint, get_first_day, get_last_day, getdate, nowdate
from hrms.api import get_attendance_for_calendar

from future.mobile.kinds import get_kind
from future.mobile.kinds.attendance import refuse_when_nothing_to_mark
from future.mobile.utils.dates import parse_date
from future.mobile.utils.session import get_session_employee, run_locked

# ASCII digits only (\d also matches Arabic-Indic digits) and nothing after: fullmatch, not
# match with $, which accepts a trailing newline.
MONTH_RE = re.compile(r"[0-9]{4}-[0-9]{2}")
# What HRMS's own Attendance Request.reason holds for every request made here; the employee's
# reason is the Regularisation Reason.
HRMS_REASON = "On Duty"
# The HRMS reasons app 1.0.2 sends instead of a Regularisation Reason.
LEGACY_REASONS = ("Work From Home", "On Duty")
MAX_EXPLANATION_LENGTH = 1000
# Attendance.status -> the key used in `days[].status` and `counts`
STATUS_KEYS = {
	"Present": "present",
	"Absent": "absent",
	"On Leave": "on_leave",
	"Half Day": "half_day",
	"Work From Home": "work_from_home",
}


@frappe.whitelist(methods=["GET"])
def calendar(month: str | None = None) -> dict:
	"""One month of the session employee's attendance, every day of it. A day's status is its
	submitted Attendance, else weekly_off / holiday from the employee's holiday list, else None
	(attendance beats a holiday, as in HRMS)."""
	return calendar_for(get_session_employee(), month)


def calendar_for(employee: str, month: str | None) -> dict:
	"""The calendar() body for any employee; the caller decides who may see it."""
	today = getdate(nowdate())
	joining = frappe.db.get_value("Employee", employee, "date_of_joining")
	min_month = get_first_day(joining) if joining else get_first_day(add_months(today, -12))
	max_month = get_first_day(add_months(today, 12))

	if month is None or month == "":
		first = get_first_day(today)
	else:
		first = _parse_month(month)
	if first < min_month or first > max_month:
		frappe.throw(_("This month is outside your attendance history."), frappe.ValidationError)
	last = getdate(get_last_day(first))

	attendance = get_attendance_for_calendar(employee, first, last)
	holidays = _holidays(employee, first, last)
	counts = dict.fromkeys(STATUS_KEYS.values(), 0)
	days = []
	day = first
	while day <= last:
		status, holiday = None, None
		if day in attendance:
			status = STATUS_KEYS.get(attendance[day])
			if status:
				counts[status] += 1
		elif day in holidays:
			description, weekly_off = holidays[day]
			status = "weekly_off" if weekly_off else "holiday"
			holiday = None if weekly_off else description
		days.append({"date": day.isoformat(), "status": status, "holiday": holiday})
		day = getdate(add_days(day, 1))
	return {
		"month": first.strftime("%Y-%m"),
		"today": today.isoformat(),
		"min_month": min_month.strftime("%Y-%m"),
		"max_month": max_month.strftime("%Y-%m"),
		"days": days,
		"counts": counts,
	}


def _parse_month(month: str):
	if not isinstance(month, str) or not MONTH_RE.fullmatch(month):
		frappe.throw(_("Invalid month."), frappe.ValidationError)
	year, number = int(month[:4]), int(month[5:])
	if not 1 <= number <= 12 or year < 1900:
		frappe.throw(_("Invalid month."), frappe.ValidationError)
	return getdate(f"{month}-01")


def _holidays(employee: str, first, last) -> dict:
	"""{date: (description, weekly_off)}; a non-weekly holiday wins when a date has both."""
	holiday_list = get_holiday_list_for_employee(employee, raise_exception=False)
	if not holiday_list:
		return {}
	rows = frappe.get_all(
		"Holiday",
		filters={"parent": holiday_list, "holiday_date": ["between", [first, last]]},
		fields=["holiday_date", "description", "weekly_off"],
		order_by="holiday_date asc, weekly_off desc",
	)
	out = {}
	for r in rows:
		out[getdate(r.holiday_date)] = (r.description, bool(r.weekly_off))
	return out


def reason_required() -> bool:
	"""Future Connect Settings "Regularisation Reason Required" (off until every phone is on 1.0.3)."""
	from future.mobile.connect.context import get_settings

	return bool(cint(get_settings().get("require_regularisation_reason")))


@frappe.whitelist()
def reasons() -> list[dict]:
	"""The Regularisation Reasons a new request may name, in HR's order."""
	return frappe.get_all(
		"Regularisation Reason",
		filters={"enabled": 1},
		fields=["name", "reason", "needs_punch_type"],
		order_by="sort_order asc, name asc",
	)


@frappe.whitelist(methods=["POST"])
def request_create(
	from_date: str,
	to_date: str,
	reason_id: str = "",
	missed_punch: str = "",
	explanation: str = "",
	half_day: int = 0,
	half_day_date: str | None = None,
	include_holidays: int = 0,
	reason: str = "",
) -> dict:
	"""Create an Open Attendance Request for the session employee.

	`reason` is what app 1.0.2 sends (Work From Home / On Duty, no Regularisation Reason); it is
	accepted only while Future Connect Settings "Regularisation Reason Required" is off.

	The insert runs with the caller's own permissions; HRMS validates the dates (future dates are
	allowed; not before joining or after relieving), the shift, the half-day date and overlap with
	the employee's other requests, drafts included."""
	employee = get_session_employee()
	hrms_reason = HRMS_REASON
	if not reason_id and reason in LEGACY_REASONS and not reason_required():
		hrms_reason, rule = reason, None  # app 1.0.2
	else:
		if not reason_id:
			frappe.throw(_("Choose a reason for the regularisation."))
		rule = frappe.db.get_value(
			"Regularisation Reason", reason_id, ["enabled", "needs_punch_type"], as_dict=True
		)
		if not rule or not rule.enabled:
			frappe.throw(_("Choose a reason for the regularisation."))
	missed_punch = (missed_punch or "").strip().upper()
	if rule and rule.needs_punch_type:
		if missed_punch not in ("IN", "OUT"):
			frappe.throw(_("Say whether the missed punch was IN or OUT."))
	else:
		missed_punch = ""
	if not from_date or not to_date:
		frappe.throw(_("From date and to date are required."))
	from_date, to_date = parse_date(from_date), parse_date(to_date)
	half_day = 1 if cint(half_day) else 0
	if not half_day:
		half_day_date = None
	elif half_day_date:
		half_day_date = parse_date(half_day_date)  # HRMS checks it lies within the dates
	elif from_date == to_date:
		half_day_date = from_date
	else:
		frappe.throw(_("Choose the half-day date."))
	explanation = (explanation or "").strip()
	if len(explanation) > MAX_EXPLANATION_LENGTH:
		frappe.throw(_("Explanation is too long."))

	values = {
		"doctype": "Attendance Request",
		"employee": employee,
		"company": frappe.db.get_value("Employee", employee, "company"),
		"from_date": from_date,
		"to_date": to_date,
		"half_day": half_day,
		"half_day_date": half_day_date,
		"reason": hrms_reason,
		"custom_regularisation_reason": reason_id or None,
		"custom_missed_punch": missed_punch,
		"explanation": explanation,
		"include_holidays": 1 if cint(include_holidays) else 0,
	}

	def insert(track):
		doc = track(frappe.get_doc(dict(values)))
		resolve_shift(doc)
		refuse_when_nothing_to_mark(
			doc,
			_(
				"Nothing to request: every day in this range is a holiday, on leave or already marked that way."
			),
		)
		doc.insert()
		return {"name": doc.name, "status": get_kind("attendance").status(doc)}

	# A double tap (or an app retry) must create one draft: queue on this employee's lock, after
	# which HRMS's overlap check (plain reads, drafts included) sees the draft the other request
	# committed and refuses the second one.
	return run_locked(employee, insert)


def resolve_shift(doc) -> None:
	"""HRMS needs the request's shift when more than one dated Shift Assignment covers the whole
	period (AttendanceRequest.validate_shifts throws "There are multiple shifts assigned ...",
	which the app's employee cannot answer: the form has no shift). Then the request takes the
	shift the employee works in that period: of the assignments HRMS considers, the one starting
	latest (the newest on a tie), as current_shift chooses today's. With one or none HRMS decides
	as before."""
	if doc.shift or len(active_shifts(doc)) < 2:
		return
	assignment = frappe.qb.DocType("Shift Assignment")
	rows = (
		frappe.qb.from_(assignment)
		.select(assignment.shift_type)
		.where(
			(assignment.docstatus == 1)
			& (assignment.employee == doc.employee)
			& (assignment.start_date <= doc.from_date)
			& (assignment.end_date >= doc.to_date)
		)
		.orderby(assignment.start_date, order=frappe.qb.desc)
		.orderby(assignment.creation, order=frappe.qb.desc)
		.limit(1)
	).run(pluck=True)
	if rows:
		doc.shift = rows[0]


def active_shifts(doc) -> list[str]:
	"""The shifts HRMS asks the request to choose between (validate_shifts). HRMS 16 works them out
	per date (get_shifts_by_date) and passes the result to get_active_shifts; HRMS 15 takes none."""
	if hasattr(doc, "get_shifts_by_date"):
		shifts_by_date, _allowed = doc.get_shifts_by_date()
		return doc.get_active_shifts(shifts_by_date)
	return doc.get_active_shifts()
