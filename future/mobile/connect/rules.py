"""Edfuture leave and regularisation rules, run from the Leave Application and Attendance Request validate hooks."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_first_day, get_last_day, getdate

from future.hr.consultant.policy import validate_consultant_leave
from future.mobile.connect import leave_rules
from future.mobile.connect.context import get_settings, hr_records_for_other
from future.mobile.connect.leave_days import working_days_since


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
	leave_rules.validate(doc)


def validate_attendance_request(doc, method=None):
	"""A new request names a Regularisation Reason (and IN / OUT when the reason needs it); requests
	saved before that stay as they are. The monthly cap counts the requests whose reason counts
	toward it, and legacy ones (no reason) the old way, by an HRMS reason other than On Duty."""
	reason = None
	if doc.is_new():
		reason = _require_regularisation_reason(doc)
	elif doc.get("custom_regularisation_reason"):
		reason = frappe.db.get_value(
			"Regularisation Reason",
			doc.custom_regularisation_reason,
			["needs_punch_type", "counts_toward_limit"],
			as_dict=True,
		)
	if reason and not reason.needs_punch_type and doc.get("custom_missed_punch"):
		# Desk too: a reason without IN / OUT never keeps a stale missed punch for approvers to see
		doc.custom_missed_punch = None
	if not _counts_toward_cap(doc, reason):
		return
	_check_regularisation_age(doc)
	cap = cint(get_settings().regularisation_max_per_month)
	used = regularisations_used(
		doc.employee, getdate(get_first_day(doc.from_date)), getdate(get_last_day(doc.from_date)), doc.name
	)
	if used + 1 > cap:
		frappe.throw(_("Only {0} regularisation requests are allowed per month.").format(cap))


def _check_regularisation_age(doc):
	"""A new request, or one whose date moves, must be within `regularisation_max_age_days` working
	days of its date. 0 = no limit; HR recording for someone else is exempt (LP-11)."""
	limit = cint(get_settings().get("regularisation_max_age_days"))
	if not limit or not (doc.is_new() or doc.has_value_changed("from_date")):
		return
	if hr_records_for_other(doc.employee):
		return
	if working_days_since(doc.employee, doc.from_date) > limit:
		frappe.throw(
			_("A regularisation must be requested within {0} working days. {1} is too long ago.").format(
				limit, frappe.utils.formatdate(doc.from_date)
			)
		)


def counting_reasons() -> list[str]:
	"""The Regularisation Reasons whose requests count toward the monthly limit (disabled ones too:
	requests made with them still count)."""
	return frappe.get_all("Regularisation Reason", {"counts_toward_limit": 1}, pluck="name")


def regularisations_used(employee: str, first, last, exclude: str | None = None) -> int:
	"""The employee's requests starting from `first` to `last` that count toward the monthly limit:
	not cancelled or rejected, with a reason that counts, or legacy ones (no reason) the old way,
	by an HRMS reason other than On Duty."""
	filters = {
		"employee": employee,
		"docstatus": ("<", 2),
		"hr_api_rejected": 0,
		"from_date": ("between", [first, last]),
	}
	if exclude:
		filters["name"] = ("!=", exclude)
	used = frappe.db.count(
		"Attendance Request",
		{**filters, "custom_regularisation_reason": ("is", "not set"), "reason": ("!=", "On Duty")},
	)
	counting = counting_reasons()
	if counting:
		used += frappe.db.count(
			"Attendance Request", {**filters, "custom_regularisation_reason": ("in", counting)}
		)
	return used


def _require_regularisation_reason(doc):
	"""The enabled Regularisation Reason a new request names, or a clear error. Without one, a
	request is accepted the legacy way (HRMS reason only) while the reason is not required."""
	if not doc.get("custom_regularisation_reason"):
		from future.mobile.api.v1.attendance import reason_required

		if not reason_required():
			return None
		frappe.throw(_("Choose a reason for the regularisation."))
	reason = frappe.db.get_value(
		"Regularisation Reason",
		doc.custom_regularisation_reason,
		["enabled", "needs_punch_type", "counts_toward_limit"],
		as_dict=True,
	)
	if not reason or not reason.enabled:
		frappe.throw(_("{0} is not an available reason.").format(doc.custom_regularisation_reason))
	if reason.needs_punch_type and doc.get("custom_missed_punch") not in ("IN", "OUT"):
		frappe.throw(_("Say whether the missed punch was IN or OUT."))
	return reason


def _counts_toward_cap(doc, reason) -> bool:
	if reason:
		return bool(reason.counts_toward_limit)
	return doc.get("reason") != "On Duty"  # legacy: no reason chosen
