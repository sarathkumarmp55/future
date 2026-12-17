"""The attendance calendar of Future Connect: one month, a short code per day.

Precedence per day: approved leave > holiday > attendance > approved regularisation / on duty >
week off. Pending requests only set `pending`; they never change the code. The month's rows come
from a handful of queries and are assembled in Python (no per-day queries).
"""

import frappe
from frappe.utils import add_days, cint, get_last_day, getdate, nowdate

from future.mobile.api.v1.attendance import _holidays, _parse_month
from future.mobile.connect import codes
from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.connect.rules import counting_reasons

LOP = codes.LOP
ATTENDANCE_CODES = {"Present": "PR", "Absent": "AB", "Work From Home": "PR"}


def leave_code(leave_type: str | None, lwps: set, settings=None) -> str:
	"""The calendar code of a leave type: LOP for leave without pay, else its code (connect.codes)."""
	return codes.code_for(leave_type, lwps)


def _dates(first, last, start, end):
	"""The dates of [start, end] inside [first, last]."""
	day, stop = max(getdate(start), first), min(getdate(end), last)
	while day <= stop:
		yield day
		day = getdate(add_days(day, 1))


@connect_api(methods=["GET"])
def month(month: str | None = None) -> dict:
	employee = current_employee()
	today = getdate(nowdate())
	first = _parse_month(month) if month else getdate(today.replace(day=1))
	days, summary = _month(employee.name, first)
	return {
		"month": first.strftime("%Y-%m"),
		"days": days,
		"legend": codes.legend(),
		"summary": summary,
	}


def month_summary(employee: str, first) -> dict:
	"""The month's summary as `month` gives it (present, absent, leave, od, lop, week_off, holiday), for
	`employee` and the month starting `first`. Future ESS's Home counts its Days Present from it, so both
	apps show the same figure."""
	return _month(employee, getdate(first))[1]


def _month(name: str, first) -> tuple[list[dict], dict]:
	"""(days, summary) of the month starting `first` for employee `name`."""
	last = getdate(get_last_day(first))
	settings = get_settings()
	emp = frappe.db.get_value("Employee", name, ["date_of_joining", "relieving_date"], as_dict=True)
	joining = getdate(emp.date_of_joining) if emp.date_of_joining else None
	relieving = getdate(emp.relieving_date) if emp.relieving_date else None

	types = frappe.get_all("Leave Type", fields=["name", "is_lwp", "include_holiday"])
	lwps = {t.name for t in types if t.is_lwp}
	with_holidays = {t.name for t in types if t.include_holiday}
	holidays = _holidays(name, first, last)

	attendance = {}
	for r in frappe.get_all(
		"Attendance",
		filters={"employee": name, "docstatus": 1, "attendance_date": ["between", [first, last]]},
		fields=["attendance_date", "status", "leave_type"],
	):
		attendance[getdate(r.attendance_date)] = r

	approved_leave, pending = {}, set()
	for r in frappe.get_all(
		"Leave Application",
		filters={
			"employee": name,
			"docstatus": ["<", 2],
			"from_date": ["<=", last],
			"to_date": [">=", first],
		},
		fields=["leave_type", "from_date", "to_date", "half_day", "half_day_date", "status", "docstatus"],
		order_by="creation asc",
	):
		if r.docstatus == 1 and r.status == "Approved":
			code = leave_code(r.leave_type, lwps, settings)
			for day in _dates(first, last, r.from_date, r.to_date):
				# HRMS deducts a holiday / week off only for a type with include_holiday
				if day in holidays and r.leave_type not in with_holidays:
					continue
				half = bool(cint(r.half_day)) and (
					getdate(r.half_day_date) == day if r.half_day_date else r.from_date == r.to_date
				)
				if day in approved_leave and not approved_leave[day][1]:
					continue  # a full day already stands
				approved_leave[day] = (code, half)
		elif r.docstatus == 0 and r.status == "Open":
			pending.update(_dates(first, last, r.from_date, r.to_date))

	regularised = {}
	counting = set(counting_reasons())
	for r in frappe.get_all(
		"Attendance Request",
		filters={
			"employee": name,
			"docstatus": ["<", 2],
			"from_date": ["<=", last],
			"to_date": [">=", first],
		},
		fields=[
			"reason",
			"custom_regularisation_reason",
			"from_date",
			"to_date",
			"docstatus",
			"hr_api_rejected",
		],
		order_by="creation asc",
	):
		if r.docstatus == 1:
			# RG is a request that counts toward the monthly limit (see rules.regularisations_used)
			if r.custom_regularisation_reason:
				code = "RG" if r.custom_regularisation_reason in counting else "OD"
			else:
				code = "OD" if r.reason == "On Duty" else "RG"
			for day in _dates(first, last, r.from_date, r.to_date):
				if regularised.get(day) != "OD":
					regularised[day] = code
		elif not cint(r.hr_api_rejected):
			pending.update(_dates(first, last, r.from_date, r.to_date))

	days, summary = [], dict.fromkeys(("present", "absent", "leave", "od", "lop", "week_off", "holiday"), 0.0)
	day = first
	while day <= last:
		code = half_code = None
		is_pending = False
		if (joining and day < joining) or (relieving and day > relieving):
			pass
		else:
			is_pending = day in pending
			att = attendance.get(day)
			if day in approved_leave:
				code, half = approved_leave[day]
				half_code = "PR" if half else None
			elif day in holidays:
				code = "WO" if holidays[day][1] else "H"
			elif att and att.status in ATTENDANCE_CODES:
				code = ATTENDANCE_CODES[att.status]
			elif att and att.status in ("On Leave", "Half Day"):
				code = leave_code(att.leave_type, lwps, settings) if att.leave_type else (
					"AB" if att.status == "Half Day" else None
				)
				half_code = "PR" if att.status == "Half Day" else None
			elif day in regularised:
				code = regularised[day]
		_count(summary, code, half_code)
		days.append({"date": day.isoformat(), "code": code, "half_code": half_code, "pending": is_pending})
		day = getdate(add_days(day, 1))
	return days, {k: (int(v) if v == int(v) else v) for k, v in summary.items()}


def _count(summary: dict, code: str | None, half_code: str | None) -> None:
	if not code:
		return
	weight = 0.5 if half_code else 1.0
	if half_code:
		summary["present"] += 0.5
	if code in ("PR", "RG"):
		summary["present"] += weight
	elif code == "AB":
		summary["absent"] += weight
	elif code == "OD":
		summary["od"] += weight
	elif code == LOP:
		summary["lop"] += weight
	elif code == "WO":
		summary["week_off"] += weight
	elif code == "H":
		summary["holiday"] += weight
	else:  # any leave code
		summary["leave"] += weight
