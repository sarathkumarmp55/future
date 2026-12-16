"""Edfuture leave and regularisation rules, run from the Leave Application and Attendance Request validate hooks."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_first_day, get_last_day, getdate
from hrms.hr.doctype.leave_application.leave_application import get_number_of_leave_days
from hrms.utils.holiday_list import get_holiday_list_for_employee

from future.hr.consultant.policy import validate_consultant_leave
from future.mobile.connect.context import get_settings

IGNORED_STATUSES = ("Rejected", "Cancelled")


def split_by_month(from_date, to_date, half_day_date=None) -> list[tuple]:
	"""Cut a date range at calendar-month ends: [(from, to, half_day_date or None), ...].
	The half day date stays only on the part that contains it."""
	from_date, to_date = getdate(from_date), getdate(to_date)
	half_day_date = getdate(half_day_date) if half_day_date else None
	parts = []
	start = from_date
	while start <= to_date:
		end = min(getdate(get_last_day(start)), to_date)
		parts.append((start, end, half_day_date if half_day_date and start <= half_day_date <= end else None))
		start = getdate(add_days(end, 1))
	return parts


def validate_leave_application(doc, method=None):
	validate_consultant_leave(doc)
	settings = get_settings()
	if doc.leave_type == settings.el_leave_type:
		_validate_earned_leave(doc, settings)
	elif doc.leave_type == settings.dot_leave_type:
		_validate_dot_leave(doc, settings)


def _days(employee, leave_type, from_date, to_date, half_day=0, half_day_date=None, name=None):
	return flt(
		get_number_of_leave_days(
			employee, leave_type, from_date, to_date, half_day, half_day_date, leave_application=name
		)
	)


def _validate_earned_leave(doc, settings):
	days = _days(
		doc.employee, doc.leave_type, doc.from_date, doc.to_date, doc.half_day, doc.half_day_date, doc.name
	)
	if not settings.el_min_days <= days <= settings.el_max_days:
		frappe.throw(
			_("Earned Leave must be between {0} and {1} days per application.").format(
				_num(settings.el_min_days), _num(settings.el_max_days)
			)
		)


def _num(value):
	value = flt(value)
	return int(value) if value == int(value) else value


def _validate_dot_leave(doc, settings):
	gender = frappe.db.get_value("Employee", doc.employee, "gender")
	if settings.dot_allowed_gender and gender != settings.dot_allowed_gender:
		frappe.throw(
			_("DOT Leave is only available to {0} employees.").format(
				_(settings.dot_allowed_gender).lower()
			)
		)

	_validate_dot_monthly_cap(doc, settings)
	_validate_dot_not_adjacent(doc)


def _month_slices(from_date, to_date):
	"""(month_start, slice_from, slice_to) for each calendar month the range touches."""
	start, end = getdate(from_date), getdate(to_date)
	while start <= end:
		month_end = getdate(get_last_day(start))
		yield getdate(get_first_day(start)), start, min(month_end, end)
		start = getdate(add_days(month_end, 1))


def _days_in_slice(row, slice_from, slice_to):
	"""Leave days of the application that fall in [slice_from, slice_to]; a half day counts in its own month."""
	lo, hi = max(getdate(row.from_date), slice_from), min(getdate(row.to_date), slice_to)
	if lo > hi:
		return 0
	half_day_date = getdate(row.half_day_date) if row.half_day and row.half_day_date else None
	half = cint(row.half_day) and (
		lo == hi == getdate(row.from_date) == getdate(row.to_date)
		or (half_day_date and lo <= half_day_date <= hi)
	)
	return _days(row.employee, row.leave_type, lo, hi, 1 if half else 0, half_day_date if half else None)


def _validate_dot_monthly_cap(doc, settings):
	cap = flt(settings.dot_max_per_month)
	for month_start, slice_from, slice_to in _month_slices(doc.from_date, doc.to_date):
		month_end = getdate(get_last_day(month_start))
		others = frappe.get_all(
			"Leave Application",
			filters={
				"employee": doc.employee,
				"leave_type": doc.leave_type,
				"docstatus": ("<", 2),
				"status": ("not in", IGNORED_STATUSES),
				"name": ("!=", doc.name or ""),
				"from_date": ("<=", month_end),
				"to_date": (">=", month_start),
			},
			fields=["employee", "leave_type", "from_date", "to_date", "half_day", "half_day_date"],
		)
		taken = sum(_days_in_slice(row, month_start, month_end) for row in others)
		mine = _days_in_slice(doc, slice_from, slice_to)
		if taken + mine > cap:
			frappe.throw(_("Only {0} day(s) of DOT Leave are allowed per month.").format(_num(cap)))


def _validate_dot_not_adjacent(doc):
	before, after = getdate(add_days(doc.from_date, -1)), getdate(add_days(doc.to_date, 1))
	if before in _off_days(doc.employee, before) or after in _off_days(doc.employee, after):
		frappe.throw(_("DOT Leave cannot be next to a holiday or week off."))


def _off_days(employee, day):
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


def validate_attendance_request(doc, method=None):
	cap = cint(get_settings().regularisation_max_per_month)
	start = getdate(get_first_day(doc.from_date))
	filters = {
		"employee": doc.employee,
		"docstatus": ("<", 2),
		"hr_api_rejected": 0,
		"reason": ("!=", "On Duty"),
		"from_date": ("between", [start, getdate(get_last_day(doc.from_date))]),
	}
	if doc.name:
		filters["name"] = ("!=", doc.name)
	if frappe.db.count("Attendance Request", filters) + 1 > cap:
		frappe.throw(_("Only {0} regularisation requests are allowed per month.").format(cap))
