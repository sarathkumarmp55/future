"""Punch state (IN / OUT) of employees for a day, for Home and My Team.

Punches are read in the employee's shift window for the day (see team._window), not the calendar
day, so a night shift running across midnight is one working period. Each punch is IN or OUT by its
log_type; a punch without one is the opposite of the one before it (the first is IN), because
biometric devices often send none. The state is the kind of the latest punch.
"""

from bisect import bisect_left
from datetime import date, datetime

import frappe
from frappe.utils import add_days, now_datetime

FORMAT = "%Y-%m-%d %H:%M:%S"
EMPTY = {"state": None, "last_time": None, "first_in": None, "last_out": None}


def _kinds(rows: list) -> list[str]:
	"""IN / OUT of each punch, in time order."""
	kinds: list[str] = []
	for row in rows:
		kind = (
			row.log_type
			if row.log_type in ("IN", "OUT")
			else ("OUT" if kinds and kinds[-1] == "IN" else "IN")
		)
		kinds.append(kind)
	return kinds


def punch_state(employees: list[str], day: date, now: datetime | None = None) -> dict[str, dict]:
	"""employee -> {state: "in" | "out" | None, last_time, first_in, last_out} for [day]. The window is
	the shift's for [day], or last night's when that night shift is still open at [now]; with no shift
	it is the calendar day. Times are "YYYY-MM-DD HH:MM:SS". One batch of queries for all employees."""
	from future.mobile.connect import team  # team imports home, which imports this module

	if not employees:
		return {}
	now = now or now_datetime()
	resolve = team._shift_resolver(employees, add_days(day, -1), day)
	before = add_days(day, -1)
	shift_names = {(e, d): resolve(e, d) for e in employees for d in (before, day)}
	shifts = team._shift_types({s for s in shift_names.values() if s})
	rows_of: dict[str, list] = {}
	for row in frappe.get_all(
		"Employee Checkin",
		filters={
			"employee": ("in", employees),
			"time": ("between", [add_days(day, -2), add_days(day, 2)]),
		},
		fields=["employee", "time", "log_type"],
		order_by="time asc",
	):
		rows_of.setdefault(row.employee, []).append(row)

	out = {}
	for employee in employees:
		window = team._window(day, shifts.get(shift_names[(employee, day)]))
		last_night = shifts.get(shift_names[(employee, before)])
		if last_night and last_night.end_time <= last_night.start_time:
			opened, closes = team._window(before, last_night)
			if opened <= now < closes:
				window = (opened, closes)
		rows = rows_of.get(employee, [])
		times = [row.time for row in rows]
		inside = rows[bisect_left(times, window[0]) : bisect_left(times, window[1])]
		if not inside:
			out[employee] = dict(EMPTY)
			continue
		kinds = _kinds(inside)
		ins = [row.time for row, kind in zip(inside, kinds) if kind == "IN"]
		outs = [row.time for row, kind in zip(inside, kinds) if kind == "OUT"]
		out[employee] = {
			"state": kinds[-1].lower(),
			"last_time": inside[-1].time.strftime(FORMAT),
			"first_in": ins[0].strftime(FORMAT) if ins else None,
			"last_out": outs[-1].strftime(FORMAT) if outs else None,
		}
	return out
