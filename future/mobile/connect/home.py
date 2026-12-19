"""Home bootstrap of Future Connect: everything the Home screen shows, in one call."""

import frappe
from frappe.utils import (
	cint,
	flt,
	get_datetime,
	get_first_day,
	get_last_day,
	getdate,
	nowdate,
)
from hrms.api import get_unread_notifications_count

from future.mobile.api.v1 import approvals, leave
from future.mobile.api.v1.bootstrap import _employee
from future.hr.consultant import policy
from future.hr.goals import policy as goals_policy
from future.hr.mrf import permissions as mrf_permissions
from future.hr.mrf import policy as mrf_policy
from future.hr.performance import policy as hr_policy
from future.mobile.connect import codes, community, holidays, social
from future.mobile.connect.context import connect_api, current_employee, get_settings
from future.mobile.connect.gate import pending_policies
from future.mobile.connect.rules import regularisations_used
from future.mobile.connect.punch import punch_state

SLIDER_MAX = 10
UPDATES_PREVIEW_MAX = 3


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
		"services": services(frappe.session.user),
	}


def services(user: str) -> dict:
	"""Which Performance / Goals / MRF / Job Openings / Referral sections the app shows: each only while
	switched on in Future HR Settings, and the team and MRF ones only for users with that scope. team_*:
	HR, management, or an RM (reportees) or HOD (a department); team_performance also for anyone named
	appraiser. mrf: whoever may raise one (management, the requester role, an HOD). mrf_approve: an HR
	Manager, the only role that decides MRFs (Future ESS's MRF Approve). jobs and referral: every
	employee. holidays: every employee, while Future Connect Settings has it on."""
	conf = hr_policy.settings()
	on = {feature: bool(cint(conf.get(f"{feature}_enabled"))) for feature in hr_policy.FEATURES}
	flags = dict.fromkeys(
		("performance", "team_performance", "goals", "team_goals", "mrf", "mrf_approve", "jobs", "referral"),
		False,
	)
	flags["holidays"] = holidays.enabled()
	flags["jobs"] = on["jobs"]
	flags["referral"] = on["referrals"]
	if not any(on[feature] for feature in ("performance", "goals", "mrf")):
		return flags
	departments = goals_policy.hod_departments(user)
	team = goals_policy.unrestricted(user) or bool(departments) or bool(goals_policy.reportees(user))
	if on["performance"]:
		flags["performance"] = True
		flags["team_performance"] = team or bool(
			frappe.db.exists("Performance Appraisal", {"appraiser_user": user})
		)
	if on["goals"]:
		flags["goals"] = True
		flags["team_goals"] = team
	if on["mrf"]:
		requester = conf.mrf_requester_role
		flags["mrf"] = (
			hr_policy.is_management(user)
			or bool(requester and requester in frappe.get_roles(user))
			or bool(departments)
			or bool(mrf_policy.verifier_departments(user))
		)
		flags["mrf_approve"] = mrf_permissions.is_decider(user)
	return flags


def _today_punch(employee: str, today) -> dict:
	punch = punch_state([employee], today)[employee]
	first = punch["first_in"]
	# back in after a break: the day is not over, so there is no OUT or hours yet
	last = None if punch["state"] == "in" else punch["last_out"]
	hours = None
	if first and last and last > first:
		hours = round((get_datetime(last) - get_datetime(first)).total_seconds() / 3600, 2)
	return {
		"in": first,
		"out": last,
		"hours": hours,
		"status": {"in": "In", "out": "Out"}.get(punch["state"], "Not punched"),
	}


def _balances() -> tuple[dict, dict]:
	"""({code: balance}, {code: label}) for every allocated leave type. Comp-off is left out unless
	show_comp_off_on_dashboard is on (client item 4: it has its own section)."""
	mco = policy.mco_leave_type()
	settings = get_settings()
	comp_off = None if cint(settings.show_comp_off_on_dashboard) else settings.comp_off_leave_type
	lwps = set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))
	out, labels = {}, {}
	for b in leave.balances():
		if b["leave_type"] == mco or b["leave_type"] in lwps:
			continue  # MCO is shown through `mco`; unpaid leave has no balance
		if comp_off and b["leave_type"] == comp_off:
			continue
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
	used = regularisations_used(employee, get_first_day(today), get_last_day(today))
	return max(0, cint(settings.regularisation_max_per_month) - used)
