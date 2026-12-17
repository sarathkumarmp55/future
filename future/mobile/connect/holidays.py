"""Holidays in the app: the employee's own holidays, week offs left out, as a list per period (one per
Holiday List in effect, as HRMS resolves them) plus the next upcoming holiday. Read-only; every employee
may read their own. 403 "Not enabled" while Future Connect Settings > Holidays is off."""

import html

import frappe
from frappe import _
from frappe.utils import add_days, cint, cstr, getdate, nowdate, strip_html_tags
from frappe.utils.data import now_datetime

from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.utils.dates import fmt_datetime

WINDOW_DAYS = 365
SEPARATOR = "|"


def enabled() -> bool:
	"""Holidays switch in Future Connect Settings; on until it is switched off."""
	value = get_settings().get("holidays_enabled")
	return True if value in (None, "") else bool(cint(value))


def _periods(employee: str, today) -> list[dict]:
	"""One period per resolved range, each limited to its Holiday List's own dates."""
	from hrms.utils.holiday_list import get_holiday_list_ranges_for_employee

	window_start = add_days(today, -WINDOW_DAYS)
	ranges = get_holiday_list_ranges_for_employee(
		employee,
		window_start,
		add_days(today, WINDOW_DAYS),
		raise_exception=False,
	)
	periods = []
	for row in ranges:
		start, end = getdate(row.from_date), getdate(row.to_date)
		list_start, list_end = frappe.db.get_value("Holiday List", row.holiday_list, ["from_date", "to_date"])
		if list_start:
			start = max(start, getdate(list_start))
		if list_end:
			end = min(end, getdate(list_end))
		if start > end:
			continue
		# a range cut only by the lookback window would get a new key every day: leave it out
		if start == getdate(window_start) and list_start and getdate(list_start) < start and end < today:
			continue
		periods.append(
			{
				"key": SEPARATOR.join((row.holiday_list, str(start), str(end))),
				"holiday_list": row.holiday_list,
				"label": f"{row.holiday_list} ({start.strftime('%d %b %Y')} - {end.strftime('%d %b %Y')})",
				"from_date": str(start),
				"to_date": str(end),
				"current": start <= today <= end,
			}
		)
	return periods


def _holidays(period: dict) -> list[frappe._dict]:
	"""The period's holidays, week offs excluded, in date order."""
	return frappe.get_all(
		"Holiday",
		filters={
			"parent": period["holiday_list"],
			"parenttype": "Holiday List",
			"weekly_off": 0,
			"holiday_date": ("between", (period["from_date"], period["to_date"])),
		},
		fields=["holiday_date", "description", "is_half_day"],
		order_by="holiday_date asc, idx asc",
	)


def _text(value) -> str:
	return " ".join(html.unescape(strip_html_tags(cstr(value))).split())


def _row(holiday, today) -> dict:
	day = getdate(holiday.holiday_date)
	return {
		"date": str(day),
		"weekday": day.strftime("%A"),
		"description": _text(holiday.description),
		"is_half_day": bool(cint(holiday.is_half_day)),
		"is_past": day < today,
	}


@connect_api(methods=["GET"])
def list(period: str | None = None) -> dict:
	"""{periods, period, holidays, next_holiday, server_time}: the periods the employee has, the chosen one
	(the one containing today unless `period` names another) with its holidays, and the first holiday
	from today on across all periods."""
	if not enabled():
		frappe.throw(_("Not enabled"), frappe.PermissionError)
	employee = current_employee()
	today = getdate(nowdate())
	periods = _periods(employee.name, today)
	result = {
		"periods": periods,
		"period": None,
		"holidays": [],
		"next_holiday": None,
		"server_time": fmt_datetime(now_datetime()),
	}
	if period:
		chosen = next((p for p in periods if p["key"] == period), None)
		if chosen is None:
			frappe.throw(_("Unknown period."), frappe.ValidationError)
	else:
		chosen = (
			next((p for p in periods if p["current"]), None)
			or next(
				(p for p in reversed(periods) if getdate(p["from_date"]) <= today),
				None,
			)
			or (periods[0] if periods else None)
		)
	if chosen is None:
		return result
	result["period"] = chosen["key"]
	result["holidays"] = [_row(h, today) for h in _holidays(chosen)]

	upcoming = [h for p in periods for h in _holidays(p) if getdate(h.holiday_date) >= today]
	if upcoming:
		first = min(upcoming, key=lambda h: getdate(h.holiday_date))
		row = _row(first, today)
		result["next_holiday"] = {
			"date": row["date"],
			"weekday": row["weekday"],
			"description": row["description"],
			"days_to": (getdate(first.holiday_date) - today).days,
		}
	return result
