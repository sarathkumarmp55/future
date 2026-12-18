"""Travel advance settlement (travel policy FHP001, TR-30): an advance paid for an approved Travel Request
is settled (claimed in an Expense Claim, or returned) within `travel_settlement_working_days` working days
(Future HR Settings, default 7) of the trip's end.

- outstanding(): every submitted Employee Advance created for a Travel Request (custom_travel_request) with
  money still to settle: paid out less claimed less returned. Working days skip the employee's Holiday
  List (holidays and weekly offs); an employee without one has Saturday and Sunday off.
- remind(): the daily job. While the policy is on, each employee with an advance past the settlement days
  gets ONE notification a day (the app's PWA Notification inbox and push), however many advances.
- The "Outstanding Travel Advances" report (future/future/report/outstanding_travel_advances) lists them
  for HR and Accounts."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_datetime, getdate, nowdate
from hrms.utils.holiday_list import get_holiday_list_for_employee

from future.hr.travel.policy import SETTINGS, enabled

DAYS_FIELD = "travel_settlement_working_days"
DEFAULT_DAYS = 7
REMINDER_PREFIX = "Settle your travel advance"
WEEKEND = (5, 6)  # Saturday, Sunday: the days off without a Holiday List
SAVEPOINT = "travel_settlement_remind"


def settlement_days() -> int:
	"""The working days allowed after the trip ends (the setting; its default when never stored)."""
	value = frappe.db.get_single_value(SETTINGS, DAYS_FIELD)
	return DEFAULT_DAYS if value in (None, "") else cint(value)


def working_days_after(employee: str, start, end) -> int:
	"""Working days after `start` up to and including `end` (0 when `end` is not after `start`)."""
	start, end = getdate(start), getdate(end)
	if end <= start:
		return 0
	holiday_list = get_holiday_list_for_employee(employee, raise_exception=False, as_on=end)
	if holiday_list:
		off = {
			getdate(d)
			for d in frappe.get_all(
				"Holiday",
				filters={"parent": holiday_list, "holiday_date": ("between", [add_days(start, 1), end])},
				pluck="holiday_date",
			)
		}
	else:
		off = None
	days = 0
	for i in range(1, (end - start).days + 1):
		day = getdate(add_days(start, i))
		if (day in off) if off is not None else (day.weekday() in WEEKEND):
			continue
		days += 1
	return days


def outstanding(today=None, filters: dict | None = None, permitted: bool = False) -> list[frappe._dict]:
	"""The advances of approved Travel Requests still to settle, oldest trip first: employee, employee_name,
	travel_request, trip_end, employee_advance, advance_amount, paid_amount, claimed_amount, return_amount,
	pending_amount, working_days (since the trip ended), days_overdue (beyond the settlement days).
	`permitted`: only the advances the session user may read (frappe.get_list: role permissions and User
	Permissions, e.g. a company restriction), as the report shows them."""
	today = getdate(today or nowdate())
	filters = filters or {}
	where = {"docstatus": 1, "custom_travel_request": ("is", "set")}
	for field in ("employee", "company"):
		if filters.get(field):
			where[field] = filters[field]
	advances = (frappe.get_list if permitted else frappe.get_all)(
		"Employee Advance",
		filters=where,
		fields=[
			"name",
			"employee",
			"employee_name",
			"company",
			"currency",
			"advance_amount",
			"paid_amount",
			"claimed_amount",
			"return_amount",
			"custom_travel_request",
		],
	)
	trips = {
		r.name: r
		for r in frappe.get_all(
			"Travel Request",
			filters={"name": ("in", sorted({a.custom_travel_request for a in advances}) or [""])},
			fields=["name", "custom_trip_end", "docstatus"],
		)
	}
	allowed = settlement_days()
	rows = []
	for a in advances:
		trip = trips.get(a.custom_travel_request)
		pending = flt(a.paid_amount) - flt(a.claimed_amount) - flt(a.return_amount)
		if not trip or cint(trip.docstatus) == 2 or not trip.custom_trip_end or flt(pending, 2) <= 0:
			continue  # a cancelled request's advance is Accounts' (TR-48), not a settlement reminder
		trip_end = getdate(get_datetime(trip.custom_trip_end))
		worked = working_days_after(a.employee, trip_end, today)
		rows.append(
			frappe._dict(
				employee=a.employee,
				employee_name=a.employee_name,
				company=a.company,
				currency=a.currency,
				travel_request=a.custom_travel_request,
				trip_end=trip_end,
				employee_advance=a.name,
				advance_amount=flt(a.advance_amount, 2),
				paid_amount=flt(a.paid_amount, 2),
				claimed_amount=flt(a.claimed_amount, 2),
				return_amount=flt(a.return_amount, 2),
				pending_amount=flt(pending, 2),
				working_days=worked,
				days_overdue=max(worked - allowed, 0),
			)
		)
	rows.sort(key=lambda r: (r.trip_end, r.employee, r.employee_advance))
	return rows


def remind(today=None) -> dict:
	"""Daily (hooks.scheduler_events): one notification a day per employee with an advance past the
	settlement days. Does nothing while the policy is off. Returns {"reminded": n}."""
	result = {"reminded": 0}
	if not enabled():
		return result
	today = getdate(today or nowdate())
	due: dict[str, list] = {}
	for row in outstanding(today):
		if row.days_overdue > 0:
			due.setdefault(row.employee, []).append(row)
	allowed = settlement_days()
	for employee, rows in due.items():
		frappe.db.savepoint(SAVEPOINT)
		try:
			if _remind(employee, rows, allowed, today):
				result["reminded"] += 1
		except Exception:  # noqa: BLE001 - logged below, the other employees are still reminded
			frappe.db.rollback(save_point=SAVEPOINT)
			frappe.log_error(title=f"Travel: settlement reminder failed for {employee}")
	return result


def _remind(employee: str, rows: list, allowed: int, today) -> bool:
	user = frappe.db.get_value("Employee", employee, "user_id")
	if not user:
		return False
	if frappe.db.exists(
		"PWA Notification",
		{
			"to_user": user,
			"message": ("like", f"{REMINDER_PREFIX}%"),
			"creation": (">=", get_datetime(f"{today} 00:00:00")),
		},
	):
		return False  # once a day
	if len(rows) == 1:
		row = rows[0]
		message = _("{0}: {1} of {2} for {3}, whose trip ended {4} working days ago. Allowed: {5}.").format(
			REMINDER_PREFIX,
			_money(row.pending_amount, row.currency),
			row.employee_advance,
			row.travel_request,
			row.working_days,
			allowed,
		)
	else:
		message = _("{0}s: {1} advances ({2}) are past the {3} working days allowed after the trip.").format(
			REMINDER_PREFIX, len(rows), ", ".join(r.employee_advance for r in rows), allowed
		)
	frappe.get_doc(
		{
			"doctype": "PWA Notification",
			"from_user": "Administrator",
			"to_user": user,
			"message": message,
			"reference_document_type": "Employee Advance",
			"reference_document_name": rows[0].employee_advance,
		}
	).insert(ignore_permissions=True)
	return True


def _money(amount, currency) -> str:
	from frappe.utils import fmt_money

	return fmt_money(amount, 2, currency)
