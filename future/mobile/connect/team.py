"""My Team: who a user manages in Future Connect.

An employee is in a user's team when the user is their reporting manager, their leave approver, or
the HOD of their department (or of a department below it). HR Managers see everyone while
Future Connect Settings.team_hr_sees_all is on. Left employees and the user themself are never members.
"""

import re
from bisect import bisect_left
from collections import Counter
from datetime import date, datetime, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_last_day, getdate, now_datetime, nowdate
from hrms.hr.doctype.leave_application.leave_application import (
	get_allocation_expiry_for_cf_leaves,
	get_leave_allocation_records,
	get_leaves_for_period,
	get_manually_expired_leaves,
	get_remaining_leaves,
)
from hrms.utils.holiday_list import (
	get_holiday_list_assignments,
	resolve_holiday_list_assignment,
)

from future.hr.consultant import policy
from future.hr.consultant.policy import consultant_group
from future.mobile.api.v1.attendance import calendar_for
from future.mobile.connect import codes, community
from future.mobile.connect.context import connect_api, get_settings
from future.mobile.connect.punch import punch_state


def _today() -> date:
	return getdate(nowdate())


MAX_PAGE_LENGTH = 100
MAX_LOOKAHEAD_DAYS = 90
OFF_STATUSES = ("holiday", "week_off")


def _own_employees(user: str) -> list[str]:
	return frappe.get_all("Employee", filters={"user_id": user}, pluck="name")


def team_of(user: str) -> list[str]:
	"""Employee names in the user's team, sorted by employee_name."""
	own = _own_employees(user)
	base = {"status": "Active"}
	if own:
		base["name"] = ("not in", own)

	members: set[str] = set()
	if get_settings().team_hr_sees_all and "HR Manager" in frappe.get_roles(user):
		members.update(frappe.get_all("Employee", filters=base, pluck="name"))
	else:
		if own:
			members.update(
				frappe.get_all("Employee", filters={**base, "reports_to": ("in", own)}, pluck="name")
			)
		members.update(frappe.get_all("Employee", filters={**base, "leave_approver": user}, pluck="name"))
		if own:
			bounds = frappe.get_all("Department", filters={"custom_hod": ("in", own)}, fields=["lft", "rgt"])
			for bound in bounds:
				departments = frappe.get_all(
					"Department", filters={"lft": (">=", bound.lft), "rgt": ("<=", bound.rgt)}, pluck="name"
				)
				members.update(
					frappe.get_all(
						"Employee", filters={**base, "department": ("in", departments)}, pluck="name"
					)
				)
	if not members:
		return []
	return frappe.get_all(
		"Employee",
		filters={"name": ("in", list(members))},
		order_by="employee_name asc, name asc",
		pluck="name",
	)


def in_team(user: str, employee: str) -> bool:
	return employee in team_of(user)


def require_member(employee: str) -> None:
	"""Raises PermissionError unless the employee is in the session user's team."""
	if not in_team(frappe.session.user, employee):
		frappe.throw(_("This employee is not in your team."), frappe.PermissionError)


def team_size(user: str) -> int:
	return len(team_of(user))


def _holiday_lists(employees: list[str], day: date) -> dict[str, list[str]]:
	"""holiday list -> employees on it for [day]. HRMS 16 resolves lists from Holiday List Assignments, so
	all assignments are read in one query."""
	company_of = dict(
		frappe.get_all(
			"Employee", filters={"name": ("in", employees)}, fields=["name", "company"], as_list=True
		)
	)
	assignments = get_holiday_list_assignments([*employees, *set(company_of.values())])
	by_list = {}
	for employee in employees:
		company = company_of.get(employee)
		assignment = resolve_holiday_list_assignment(
			assignments.get(employee, []), assignments.get(company, []), day
		)
		if assignment:
			by_list.setdefault(assignment.holiday_list, []).append(employee)
	return by_list


def _holiday_kinds(employees: list[str], day: date) -> dict[str, str]:
	"""employee -> "holiday" / "week_off" for those whose holiday list has [day]; one query per list."""
	kinds: dict[str, str] = {}
	for holiday_list, members in _holiday_lists(employees, day).items():
		row = frappe.db.get_value(
			"Holiday", {"parent": holiday_list, "holiday_date": day}, "weekly_off", as_dict=True
		)
		if row:
			kind = "week_off" if cint(row.weekly_off) else "holiday"
			kinds.update(dict.fromkeys(members, kind))
	return kinds


def today_status(employees: list[str], day: date) -> dict[str, str]:
	"""Each employee's status on [day]: on_leave, half_day_leave, holiday, week_off, present, absent or
	not_punched, in that priority. Batch queries only: leaves, checkins, attendance, holiday lists."""
	if not employees:
		return {}
	leaves = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", employees),
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", day),
			"to_date": (">=", day),
		},
		fields=["employee", "half_day", "half_day_date"],
	)
	leave_kind: dict[str, str] = {}
	for row in leaves:
		is_half = cint(row.half_day) and row.half_day_date and getdate(row.half_day_date) == day
		if is_half:
			leave_kind.setdefault(row.employee, "half_day_leave")
		else:
			leave_kind[row.employee] = "on_leave"
	checkins = {
		row.employee
		for row in frappe.get_all(
			"Employee Checkin",
			filters={"employee": ("in", employees), "time": ("between", [day, add_days(day, 1)])},
			fields=["employee", "time"],
		)
		if getdate(row.time) == day
	}
	attendance = {
		row.employee: row.status
		for row in frappe.get_all(
			"Attendance",
			filters={"employee": ("in", employees), "attendance_date": day, "docstatus": 1},
			fields=["employee", "status"],
		)
	}
	holidays = _holiday_kinds([e for e in employees if e not in leave_kind], day)

	out: dict[str, str] = {}
	for employee in employees:
		status = attendance.get(employee)
		if employee in leave_kind:
			out[employee] = leave_kind[employee]
		elif status == "On Leave":
			out[employee] = "on_leave"
		elif employee in holidays:
			out[employee] = holidays[employee]
		elif employee in checkins or status in ("Present", "Work From Home", "Half Day"):
			out[employee] = "present"
		elif status == "Absent":
			out[employee] = "absent"
		else:
			out[employee] = "not_punched"
	return out


GROUPS = ("team", "consultants")


def _group_filter(group: str) -> tuple | None:
	"""The Employee.custom_payroll_group filter of a group: consultants are exactly the consultant group.
	None means no filter (team, with no consultant group set); consultants with none set is empty, which
	callers check with _no_consultants."""
	if group not in GROUPS:
		frappe.throw(_("Group must be team or consultants."))
	name = consultant_group()
	if not name:
		return None
	return ("=" if group == "consultants" else "!=", name)


def _no_consultants(group: str) -> bool:
	return group == "consultants" and not consultant_group()


@connect_api(methods=["GET"])
def summary(group: str = "team") -> dict:
	"""Headcount per department, today's status counts and who is in / out now, for one group of the
	team ("team" = non-consultants, "consultants"); has_consultants says whether the team has any."""
	_group_filter(group)
	members = team_of(frappe.session.user)
	day = _today()
	rows = (
		frappe.get_all(
			"Employee",
			filters={"name": ("in", members)},
			fields=["name", "department", "custom_payroll_group"],
		)
		if members
		else []
	)
	consultant = consultant_group()
	is_consultant = {row.name: bool(consultant) and row.custom_payroll_group == consultant for row in rows}
	chosen = [name for name in members if is_consultant.get(name) == (group == "consultants")]
	in_group = set(chosen)
	by_department = Counter(row.department or "" for row in rows if row.name in in_group)
	statuses = Counter(today_status(chosen, day).values())
	punches = Counter(state["state"] for state in punch_state(chosen, day).values())
	return {
		"total": len(chosen),
		"has_consultants": any(is_consultant.values()),
		"by_department": [
			{"department": name, "count": count}
			for name, count in sorted(by_department.items(), key=lambda kv: (-kv[1], kv[0]))
		],
		"today": {
			"present": statuses["present"],
			"on_leave": statuses["on_leave"] + statuses["half_day_leave"],
			"absent": statuses["absent"],
			"not_punched": statuses["not_punched"],
			"off": sum(statuses[k] for k in OFF_STATUSES),
		},
		"in_now": punches["in"],
		"out_now": punches["out"],
	}


@connect_api(methods=["GET"])
def members(
	search: str = "", department: str = "", group: str = "team", start: int = 0, page_length: int = 30
) -> list[dict]:
	"""A page of one group of the user's team ("team" = non-consultants, "consultants"), by employee
	name, optionally filtered by name, code or designation and by department."""
	group_filter = _group_filter(group)
	team = team_of(frappe.session.user)
	start = max(cint(start), 0)
	page_length = min(max(cint(page_length), 1), MAX_PAGE_LENGTH)
	if not team or _no_consultants(group):
		return []
	filters: dict = {"name": ("in", team)}
	if group_filter:
		filters["custom_payroll_group"] = group_filter
	if department:
		filters["department"] = department
	or_filters = None
	if search:
		like = f"%{search}%"
		or_filters = {
			"employee_name": ("like", like),
			"name": ("like", like),
			"designation": ("like", like),
		}
	rows = frappe.get_all(
		"Employee",
		filters=filters,
		or_filters=or_filters,
		fields=["name", "employee_name", "designation", "department", "image"],
		order_by="employee_name asc, name asc",
		offset=start,
		limit=page_length,
	)
	names = [row.name for row in rows]
	statuses = today_status(names, _today())
	punches = punch_state(names, _today())
	return [
		{
			"employee": row.name,
			"name": row.employee_name,
			"code": row.name,
			"designation": row.designation,
			"department": row.department,
			"image_url": community.image_url(row.name, row.image),
			"today_status": statuses[row.name],
			"punch": {"state": punches[row.name]["state"], "time": punches[row.name]["last_time"]},
		}
		for row in rows
	]


def _stamp(day: date, offset) -> datetime:
	"""[day] at a time-of-day offset (a timedelta as Frappe returns Time fields)."""
	return datetime.combine(day, datetime.min.time()) + (offset or timedelta())


def _shift_types(names: set[str]) -> dict[str, frappe._dict]:
	if not names:
		return {}
	rows = frappe.get_all(
		"Shift Type",
		filters={"name": ("in", list(names))},
		fields=[
			"name",
			"start_time",
			"end_time",
			"late_entry_grace_period",
			"early_exit_grace_period",
			"begin_check_in_before_shift_start_time",
			"allow_check_out_after_shift_end_time",
		],
	)
	return {row.name: row for row in rows}


def _shift_resolver(employees: list[str], first: date, last: date):
	"""resolve(employee, day) -> Shift Type name or None: the active Shift Assignment covering the day
	(latest start wins), else Employee.default_shift. Two queries for the whole set of employees."""
	assignments: dict[str, list] = {}
	for row in frappe.get_all(
		"Shift Assignment",
		filters={
			"employee": ("in", employees),
			"docstatus": 1,
			"status": "Active",
			"start_date": ("<=", last),
		},
		fields=["employee", "shift_type", "start_date", "end_date"],
		order_by="start_date asc",
	):
		if not row.end_date or getdate(row.end_date) >= first:
			assignments.setdefault(row.employee, []).append(row)
	defaults = dict(
		frappe.get_all(
			"Employee", filters={"name": ("in", employees)}, fields=["name", "default_shift"], as_list=True
		)
	)

	def resolve(employee: str, day: date) -> str | None:
		chosen = None
		for row in assignments.get(employee, ()):
			if getdate(row.start_date) <= day and (not row.end_date or getdate(row.end_date) >= day):
				chosen = row.shift_type
		return chosen or defaults.get(employee) or None

	return resolve


def _window(day: date, shift) -> tuple[datetime, datetime]:
	"""Where a day's punches are looked for: the calendar day, or for a night shift (one that ends
	at or before it starts) from before the shift start until after the next morning's end."""
	if shift and shift.end_time <= shift.start_time:
		return (
			_stamp(day, shift.start_time)
			- timedelta(minutes=cint(shift.begin_check_in_before_shift_start_time)),
			_stamp(add_days(day, 1), shift.end_time)
			+ timedelta(minutes=cint(shift.allow_check_out_after_shift_end_time)),
		)
	return _stamp(day, None), _stamp(add_days(day, 1), None)


def _review_range(
	employees: list[str], days: list[date], now: datetime | None = None
) -> dict[tuple[str, date], dict]:
	"""Punch review for every (employee, day). Four batch queries: shift assignments, default shifts,
	shift types and check-ins."""
	if not employees or not days:
		return {}
	now = now or now_datetime()
	first, last = min(days), max(days)
	resolve = _shift_resolver(employees, first, last)
	shift_of = {(e, d): resolve(e, d) for e in employees for d in days}
	shifts = _shift_types({s for s in shift_of.values() if s})
	punches: dict[str, list[datetime]] = {}
	for row in frappe.get_all(
		"Employee Checkin",
		filters={
			"employee": ("in", employees),
			"time": ("between", [add_days(first, -1), add_days(last, 2)]),
		},
		fields=["employee", "time"],
		order_by="time asc",
	):
		punches.setdefault(row.employee, []).append(row.time)

	out = {}
	for (employee, day), shift_name in shift_of.items():
		shift = shifts.get(shift_name)
		start, end = _window(day, shift)
		times = punches.get(employee, [])
		inside = times[bisect_left(times, start) : bisect_left(times, end)]
		first_in = inside[0] if inside else None
		last_out = inside[-1] if len(inside) > 1 else None
		hours = round((last_out - first_in).total_seconds() / 3600, 2) if last_out else None
		row = {
			"first_in": first_in.strftime("%Y-%m-%d %H:%M:%S") if first_in else None,
			"last_out": last_out.strftime("%Y-%m-%d %H:%M:%S") if last_out else None,
			"hours": hours,
			"hours_met": None,
			"late": None,
			"early": None,
			"missing": None,
			"shift": shift.name if shift else None,
		}
		if shift:
			begins, ends = _stamp(day, shift.start_time), _stamp(day, shift.end_time)
			if ends <= begins:
				ends += timedelta(days=1)
			row["late"] = bool(
				first_in and first_in > begins + timedelta(minutes=cint(shift.late_entry_grace_period))
			)
			row["early"] = bool(
				last_out and last_out < ends - timedelta(minutes=cint(shift.early_exit_grace_period))
			)
			row["hours_met"] = bool(hours is not None and hours >= (ends - begins).total_seconds() / 3600)
		# a single punch is missing once the whole window for the day has passed; "today" is never missing
		row["missing"] = len(inside) == 1 and now >= end
		out[(employee, day)] = row
	# a holiday, week off or leave day is not a working day, so a lone punch there is not "missing"
	by_day: dict[date, list[str]] = {}
	for (employee, day), row in out.items():
		if row["missing"]:
			by_day.setdefault(day, []).append(employee)
	for day, candidates in by_day.items():
		for employee, status in today_status(candidates, day).items():
			if status in ("holiday", "week_off", "on_leave", "half_day_leave"):
				out[(employee, day)]["missing"] = False
	return out


def review_day(employees: list[str], day: date, now: datetime | None = None) -> dict[str, dict]:
	"""Punch review of each employee for [day]: first in / last out, worked hours and shift flags. The
	shift flags (late, early, hours_met) are None for employees without a shift. A working day with a single
	punch is "missing" once its window has passed (never today; not on holidays or leave days)
	has ended; [now] defaults to the current time."""
	reviews = _review_range(employees, [day], now)
	return {employee: reviews[(employee, day)] for employee in employees}


def _page(team: list[str], start, page_length) -> list[frappe._dict]:
	start = max(cint(start), 0)
	page_length = min(max(cint(page_length), 1), MAX_PAGE_LENGTH)
	if not team:
		return []
	return frappe.get_all(
		"Employee",
		filters={"name": ("in", team)},
		fields=["name", "employee_name"],
		order_by="employee_name asc, name asc",
		offset=start,
		limit=page_length,
	)


@connect_api(methods=["GET"])
def attendance(date: str, start: int = 0, page_length: int = 30) -> list[dict]:
	"""A page of the team with each member's punches, shift flags and status on [date]."""
	day = getdate(date)
	rows = _page(team_of(frappe.session.user), start, page_length)
	names = [row.name for row in rows]
	statuses = today_status(names, day)
	reviews = review_day(names, day)
	return [
		{
			"employee": row.name,
			"name": row.employee_name,
			"today_status": statuses[row.name],
			**reviews[row.name],
		}
		for row in rows
	]


def _holiday_dates(employees: list[str], first: date, last: date) -> dict[str, set[date]]:
	"""employee -> holiday and week-off dates within [first, last]; batched like _holiday_lists."""
	company_of = dict(
		frappe.get_all(
			"Employee", filters={"name": ("in", employees)}, fields=["name", "company"], as_list=True
		)
	)
	assignments = get_holiday_list_assignments([*employees, *set(company_of.values())])
	list_days: dict[tuple[str, date], None] = {}
	for employee in employees:
		company = company_of.get(employee)
		for i in range((last - first).days + 1):
			day = add_days(first, i)
			assignment = resolve_holiday_list_assignment(
				assignments.get(employee, []), assignments.get(company, []), day
			)
			if assignment:
				list_days[(employee, day)] = assignment.holiday_list
	lists = set(list_days.values())
	listed = (
		{
			(row.parent, getdate(row.holiday_date))
			for row in frappe.get_all(
				"Holiday",
				filters={"parent": ("in", list(lists)), "holiday_date": ("between", [first, last])},
				fields=["parent", "holiday_date"],
			)
		}
		if lists
		else set()
	)
	out: dict[str, set[date]] = {}
	for (employee, day), holiday_list in list_days.items():
		if (holiday_list, day) in listed:
			out.setdefault(employee, set()).add(day)
	return out


def _leave_days(employees: list[str], first: date, last: date) -> dict[str, float]:
	"""Approved leave days per employee within [first, last], counted per date the way HRMS does: holidays
	and week offs are skipped unless the Leave Type includes them, a half day counts 0.5 and overlapping
	leaves count a date once."""
	rows = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", employees),
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", last),
			"to_date": (">=", first),
		},
		fields=["employee", "leave_type", "from_date", "to_date", "half_day", "half_day_date"],
	)
	if not rows:
		return {}
	include_holiday = dict(
		frappe.get_all(
			"Leave Type",
			filters={"name": ("in", list({row.leave_type for row in rows}))},
			fields=["name", "include_holiday"],
			as_list=True,
		)
	)
	needs_lookup = sorted({row.employee for row in rows if not cint(include_holiday.get(row.leave_type))})
	holidays = _holiday_dates(needs_lookup, first, last) if needs_lookup else {}
	dated: dict[str, dict[date, float]] = {}
	for row in rows:
		skip = set() if cint(include_holiday.get(row.leave_type)) else holidays.get(row.employee, set())
		half = getdate(row.half_day_date) if cint(row.half_day) and row.half_day_date else None
		mine = dated.setdefault(row.employee, {})
		begin, finish = max(getdate(row.from_date), first), min(getdate(row.to_date), last)
		for i in range((finish - begin).days + 1):
			day = add_days(begin, i)
			if day not in skip:
				mine[day] = max(mine.get(day, 0), 0.5 if day == half else 1)
	return {employee: sum(days.values()) for employee, days in dated.items()}


@connect_api(methods=["GET"])
def attendance_month(month: str, start: int = 0, page_length: int = 30) -> list[dict]:
	"""A page of the team with each member's month counts: present days (punched in and out), late,
	early, missing-punch days and approved leave days. [month] is "YYYY-MM"."""
	if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
		frappe.throw(_("Month must look like YYYY-MM."))
	first = getdate(f"{month}-01")
	last = get_last_day(first)
	days = [add_days(first, i) for i in range((last - first).days + 1)]
	rows = _page(team_of(frappe.session.user), start, page_length)
	names = [row.name for row in rows]
	reviews = _review_range(names, days) if names else {}
	leave = _leave_days(names, first, last) if names else {}
	totals = {name: Counter() for name in names}
	for (employee, _day), review in reviews.items():
		counts = totals[employee]
		if review["first_in"] and not review["missing"]:
			counts["present"] += 1
		counts["late"] += bool(review["late"])
		counts["early"] += bool(review["early"])
		counts["missing"] += bool(review["missing"])
	return [
		{
			"employee": row.name,
			"name": row.employee_name,
			"present": totals[row.name]["present"],
			"late": totals[row.name]["late"],
			"early": totals[row.name]["early"],
			"missing": totals[row.name]["missing"],
			"leave_days": leave.get(row.name, 0),
		}
		for row in rows
	]


def _leave_balance(employee: str, leave_type: str, day: date) -> float:
	"""HRMS get_leave_balance_on minus its validate_leave_access call. That check needs Employee read
	permission, which a HOD or leave approver in the team may lack; team membership, checked by the
	caller, is the authorisation here."""
	allocation = get_leave_allocation_records(employee, day, leave_type).get(leave_type, frappe._dict())
	cf_expiry = get_allocation_expiry_for_cf_leaves(employee, leave_type, nowdate(), allocation.from_date)
	taken = get_leaves_for_period(employee, leave_type, allocation.from_date, day)
	expired = get_manually_expired_leaves(employee, leave_type, allocation.from_date, day)
	return flt(get_remaining_leaves(allocation, taken, day, cf_expiry, expired).get("leave_balance"))


def _balances(employees: list[str], day: date) -> dict[str, dict[str, float]]:
	"""employee -> {code: balance} on [day], as Home shows them: every leave type the employee has an
	allocation for, under its code (codes table), summed when two types share a code; unpaid leave
	and MCO left out. A consultant gets only their MCO available (no staff leave balances)."""
	if not employees:
		return {}
	lwps = set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))
	mco = policy.mco_leave_type()
	group = policy.consultant_group()
	consultants = set(
		frappe.get_all(
			"Employee", filters={"name": ("in", employees), "custom_payroll_group": group}, pluck="name"
		)
	)
	allocated: dict[str, list[str]] = {}
	for row in frappe.get_all(
		"Leave Allocation",
		filters={
			"employee": ("in", employees),
			"docstatus": 1,
			"from_date": ("<=", day),
			"to_date": (">=", day),
		},
		fields=["employee", "leave_type"],
		order_by="leave_type asc",
	):
		types = allocated.setdefault(row.employee, [])
		if row.leave_type not in types:
			types.append(row.leave_type)
	out = {}
	for employee in employees:
		if employee in consultants:
			out[employee] = (
				{codes.code_for(mco, lwps): flt(policy.mco_balance(employee, day)["available"])}
				if mco
				else {}
			)
			continue
		balances: dict[str, float] = {}
		for leave_type in allocated.get(employee, []):
			if leave_type == mco or leave_type in lwps:
				continue
			code = codes.code_for(leave_type, lwps)
			balances[code] = balances.get(code, 0.0) + _leave_balance(employee, leave_type, day)
		out[employee] = balances
	return out


@connect_api(methods=["GET"])
def member(employee: str, month: str | None = None) -> dict:
	"""One team member's profile, attendance calendar for [month] and leave balances; nothing else."""
	require_member(employee)
	row = frappe.db.get_value(
		"Employee",
		employee,
		["employee_name", "designation", "department", "image", "date_of_joining", "cell_number"],
		as_dict=True,
	)
	return {
		"profile": {
			"employee": employee,
			"name": row.employee_name,
			"code": employee,
			"designation": row.designation,
			"department": row.department,
			"image_url": community.image_url(employee, row.image),
			"date_of_joining": str(row.date_of_joining) if row.date_of_joining else None,
			"cell_number": row.cell_number,
		},
		"calendar": calendar_for(employee, month),
		"balances": _balances([employee], _today())[employee],
	}


@connect_api(methods=["GET"])
def leave(days: int | None = None, start: int = 0, page_length: int = 30) -> dict:
	"""Team members on approved leave from today to [days] ahead (default: the lookahead setting), and a
	page of the team's leave balances."""
	team = team_of(frappe.session.user)
	if not team:
		return {"on_leave": [], "balances": []}
	today = _today()
	settings = get_settings()
	days = max(0, min(cint(settings.team_leave_lookahead_days if days is None else days), MAX_LOOKAHEAD_DAYS))
	rows = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", team),
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", add_days(today, days)),
			"to_date": (">=", today),
		},
		fields=["employee", "employee_name", "leave_type", "from_date", "to_date", "half_day"],
		order_by="from_date asc, employee_name asc",
	)
	lwps = set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))
	page = _page(team, start, page_length)
	balances = _balances([row.name for row in page], today)
	return {
		"on_leave": [
			{
				"employee": row.employee,
				"name": row.employee_name,
				"leave_type": row.leave_type,
				"code": codes.code_for(row.leave_type, lwps),
				"from_date": str(row.from_date),
				"to_date": str(row.to_date),
				"half_day": bool(cint(row.half_day)),
			}
			for row in rows
		],
		"balances": [{"employee": row.name, "name": row.employee_name, **balances[row.name]} for row in page],
	}
