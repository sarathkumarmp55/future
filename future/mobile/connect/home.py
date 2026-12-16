"""Home bootstrap of Future Connect: everything the Home screen shows, in one call."""

import frappe
from frappe.utils import (
	add_days,
	cint,
	flt,
	get_first_day,
	get_last_day,
	getdate,
	nowdate,
)
from hrms.api import get_unread_notifications_count

from future.mobile.api.v1 import approvals, leave
from future.mobile.api.v1.bootstrap import _employee
from future.hr.consultant import policy
from future.mobile.connect import codes, community, social
from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.connect.gate import pending_policies

SLIDER_MAX = 10
UPDATES_PREVIEW_MAX = 3
# used by connect.team for its leave balances
BALANCE_CODES = {
	"cl_leave_type": "CL",
	"sl_leave_type": "SL",
	"el_leave_type": "EL",
	"comp_off_leave_type": "COFF",
}


@connect_api(methods=["GET"])
def bootstrap() -> dict:
	from future.mobile.connect import team  # team imports this module

	employee = current_employee()
	today = getdate(nowdate())
	settings = get_settings()
	celebrations = community._compute(today)
	consultant = policy.is_consultant(employee.name)
	balances, balance_labels = ({}, {}) if consultant else _balances()
	return {
		"employee": _employee(),
		"today_punch": _today_punch(employee.name, today),
		"balances": balances,
		"balance_labels": balance_labels,
		"is_consultant": consultant,
		"mco": _mco(employee.name, today) if consultant else None,
		"show_regularisation_balance": bool(cint(settings.show_regularisation_balance)),
		"show_comp_off_on_dashboard": bool(cint(settings.show_comp_off_on_dashboard)),
		"comp_off_expiry": _comp_off_expiry(employee.name, settings, today),
		"regularisations_left": _regularisations_left(employee.name, settings, today),
		"slider": social.slider()[:SLIDER_MAX],
		"celebrations_counts": {
			"birthdays": len(celebrations["birthdays"]),
			"anniversaries": len(celebrations["anniversaries"]),
			"new_joiners": len(celebrations["new_joiners"]),
		},
		"updates_preview": community.updates(0, UPDATES_PREVIEW_MAX)[:UPDATES_PREVIEW_MAX],
		"unread_notifications": get_unread_notifications_count(),
		"approvals_pending": sum(approvals.counts().values()),
		"pending_policies": [*pending_policies()],
		"team_size": team.team_size(frappe.session.user),
	}


def _today_punch(employee: str, today) -> dict:
	rows = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee, "time": ["between", [today, add_days(today, 1)]]},
		fields=["time", "log_type"],
		order_by="time asc",
	)
	rows = [r for r in rows if getdate(r.time) == today]
	if not rows:
		return {"in": None, "out": None, "hours": None, "status": "Not punched"}
	ins = [r.time for r in rows if r.log_type == "IN"]
	outs = [r.time for r in rows if r.log_type == "OUT"]
	first = ins[0] if ins else rows[0].time
	last = outs[-1] if outs else (rows[-1].time if len(rows) > 1 else None)
	if last is not None and last <= first:
		last = None
	hours = round((last - first).total_seconds() / 3600, 2) if last else None
	return {
		"in": str(first),
		"out": str(last) if last else None,
		"hours": hours,
		"status": "Out" if last else "In",
	}


def _balances() -> tuple[dict, dict]:
	"""({code: balance}, {code: label}) for every allocated leave type."""
	mco = policy.mco_leave_type()
	lwps = set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))
	out, labels = {}, {}
	for b in leave.balances():
		if b["leave_type"] == mco or b["leave_type"] in lwps:
			continue  # MCO is shown through `mco`; unpaid leave has no balance
		code = codes.code_for(b["leave_type"], lwps)
		out[code] = out.get(code, 0) + flt(b["balance"])
		labels[code] = codes.label_for(b["leave_type"])
	return out, labels


def _mco(employee: str, today) -> dict:
	m = policy.mco_balance(employee, today)
	return {k: m[k] for k in ("available", "carry_in", "per_month", "off_days")}


def _comp_off_expiry(employee: str, settings, today) -> str | None:
	if not settings.comp_off_leave_type:
		return None
	rows = frappe.get_all(
		"Leave Allocation",
		filters={
			"employee": employee,
			"leave_type": settings.comp_off_leave_type,
			"docstatus": 1,
			"from_date": ["<=", today],
			"to_date": [">=", today],
		},
		pluck="to_date",
		order_by="to_date desc",
		limit=1,
	)
	return str(getdate(rows[0])) if rows else None


def _regularisations_left(employee: str, settings, today) -> int:
	used = frappe.db.count(
		"Attendance Request",
		{
			"employee": employee,
			"docstatus": ["<", 2],
			"hr_api_rejected": 0,
			"reason": ["!=", "On Duty"],
			"from_date": ["between", [get_first_day(today), get_last_day(today)]],
		},
	)
	return max(0, cint(settings.regularisation_max_per_month) - used)
