"""Day counting shared by the leave rules (connect.leave_rules) and the regularisation rules
(connect.rules): leave days by HRMS's own count, days off on the employee's Holiday List, and
working days. It imports neither of those modules, so they can both import it."""

import frappe
from frappe.utils import add_days, cint, flt, getdate
from hrms.hr.doctype.leave_application.leave_application import get_number_of_leave_days
from hrms.utils.holiday_list import get_holiday_list_for_employee

# The search for the working day next to a date gives up after this many days off in a row.
MAX_DAYS_OFF_IN_A_ROW = 31


def leave_day_count(employee, leave_type, from_date, to_date, half_day=0, half_day_date=None, name=None):
	"""Leave days from from_date to to_date as HRMS counts them (the type's holiday setting, half day)."""
	return flt(
		get_number_of_leave_days(
			employee, leave_type, from_date, to_date, half_day, half_day_date, leave_application=name
		)
	)


def days_in_slice(row, slice_from, slice_to):
	"""Leave days of the application that fall in [slice_from, slice_to]; a half day counts in its own month."""
	lo, hi = max(getdate(row.from_date), slice_from), min(getdate(row.to_date), slice_to)
	if lo > hi:
		return 0
	half_day_date = getdate(row.half_day_date) if row.half_day and row.half_day_date else None
	half = cint(row.half_day) and (
		lo == hi == getdate(row.from_date) == getdate(row.to_date)
		or (half_day_date and lo <= half_day_date <= hi)
	)
	return leave_day_count(
		row.employee, row.leave_type, lo, hi, 1 if half else 0, half_day_date if half else None
	)


def num(value):
	"""2.0 -> 2, 1.5 -> 1.5: a day count as messages show it."""
	value = flt(value)
	return int(value) if value == int(value) else value


def off_days(employee, day):
	"""Holiday and week-off dates (as a set) of the employee's Holiday List, for the day given."""
	holiday_list = get_holiday_list_for_employee(employee, raise_exception=False, as_on=day)
	if not holiday_list:
		return set()
	return {
		getdate(d)
		for d in frappe.get_all(
			"Holiday", {"parent": holiday_list, "holiday_date": day}, pluck="holiday_date"
		)
	}


def working_day(employee, day, step):
	"""The nearest working day before (step -1) or after (step 1) the day, skipping the holidays and
	week offs of the employee's Holiday List."""
	day = getdate(add_days(day, step))
	for _i in range(MAX_DAYS_OFF_IN_A_ROW):
		if day not in off_days(employee, day):
			return day
		day = getdate(add_days(day, step))
	return None


def working_days_since(employee, from_date) -> int:
	"""Working days after `from_date` up to and including today (holidays and week offs skipped)."""
	today = getdate()
	from_date = getdate(from_date)
	if from_date >= today:
		return 0
	holiday_list = get_holiday_list_for_employee(employee, raise_exception=False, as_on=today)
	off = set()
	if holiday_list:
		off = {
			getdate(d)
			for d in frappe.get_all(
				"Holiday",
				{"parent": holiday_list, "holiday_date": ("between", [add_days(from_date, 1), today])},
				pluck="holiday_date",
			)
		}
	return sum(1 for i in range(1, (today - from_date).days + 1) if add_days(from_date, i) not in off)
