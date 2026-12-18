"""Leave policy rules set per Leave Type (its "Future Leave Rules" section), run from the Leave
Application validate hook (connect.rules.validate_leave_application) for Desk and the apps alike.

Every rule is optional: blank or 0 = no rule. Earned Leave and DOT Leave keep their Future Connect
Settings values (el_min/max_days, dot_allowed_gender, dot_max_per_month) as fallbacks; a value on the
Leave Type wins. A leave is checked when it is created, and again only while it is a draft whose
employee, type or dates change: an approved leave is never checked again."""

from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, date_diff, flt, formatdate, getdate, nowdate

from future.mobile.connect.context import get_settings
from future.mobile.connect.rules import (
	IGNORED_STATUSES,
	_days,
	_days_in_slice,
	_num,
	_off_days,
	_validate_dot_not_adjacent,
)

RULE_FIELDS = (
	"custom_allowed_gender",
	"custom_permanent_only",
	"custom_min_service_months",
	"custom_min_days_per_application",
	"custom_max_days_per_application",
	"custom_max_days_per_month",
	"custom_max_days_per_year",
	"custom_max_applications_per_service",
	"custom_max_days_per_event",
	"custom_event_window_days",
	"custom_min_notice_days",
	"custom_backdate_limit_days",
	"custom_allowed_in_notice",
	"custom_attachment_over_days",
	"custom_no_club_except",
)
# A change to any of these on a draft checks the rules again.
CHECKED_FIELDS = ("employee", "leave_type", "from_date", "to_date", "half_day", "half_day_date")
ROW_FIELDS = ["name", "employee", "leave_type", "from_date", "to_date", "half_day", "half_day_date"]
# Resignation statuses in which the employee is serving notice (future.hr.resignation): approved,
# then Notice Period, then Exit Clearance until the last working day.
NOTICE_STATUSES = ("Approved", "Notice Period", "Exit Clearance")
CONFIRMATION_DATE, EMPLOYMENT_TYPE = "Confirmation Date", "Employment Type"
# The search for the working day next to a leave gives up after this many days off in a row.
MAX_DAYS_OFF_IN_A_ROW = 31
# Ruling LP-6: these roles record retroactive or same-day leave (and LWP) for others in Desk, so the
# backdate limit and the minimum notice do not apply to that; every other rule does (LP-11: not their own).
TIMING_EXEMPT_ROLES = ("HR Manager", "HR User", "System Manager")
# Ruling LP-7: "None" as the no-club exception list = no other leave may be next to this one.
NO_EXCEPTION = "none"


def validate(doc) -> None:
	"""Refuse the Leave Application, with a message naming the rule and its limit, if it breaks a
	rule of its Leave Type."""
	if not (doc.leave_type and doc.employee and doc.from_date and doc.to_date) or not needs_check(doc):
		return
	settings = get_settings()
	ctx = frappe._dict(
		doc=doc,
		rules=rules_for(doc.leave_type, settings),
		label=_label(doc.leave_type, settings),
		from_date=getdate(doc.from_date),
		to_date=getdate(doc.to_date),
	)
	ctx.days = _days(
		doc.employee, doc.leave_type, doc.from_date, doc.to_date, doc.half_day, doc.half_day_date, doc.name
	)
	for check in (
		_check_gender,
		_check_permanent,
		_check_service,
		_check_notice_period,
		_check_min_notice,
		_check_backdate,
		_check_per_application,
		_check_attachment,
		_check_per_month,
		_check_per_year,
		_check_per_service,
		_check_per_event,
		_check_no_club,
	):
		check(ctx)
	if doc.leave_type == settings.dot_leave_type:
		_validate_dot_not_adjacent(doc)


def needs_check(doc) -> bool:
	"""New, or a draft whose employee, type or dates changed. A submitted (approved) leave, or a
	draft edited only in its description or status, is not checked again."""
	if not doc.name or doc.is_new():
		return True
	before = doc.get_doc_before_save()
	if before is None:
		before = frappe.db.get_value(
			"Leave Application", doc.name, ["docstatus", *CHECKED_FIELDS], as_dict=True
		)
	if not before:
		return True
	if cint(before.docstatus) != 0:
		return False
	return any(_norm(f, before.get(f)) != _norm(f, doc.get(f)) for f in CHECKED_FIELDS)


def _norm(fieldname, value):
	if fieldname == "half_day":
		return cint(value)
	if fieldname in ("from_date", "to_date", "half_day_date"):
		return getdate(value) if value else None
	return value or None


def rules_for(leave_type: str, settings=None) -> frappe._dict:
	"""The Leave Type's rules, with the Earned / DOT Leave settings filling the ones it leaves blank."""
	settings = settings or get_settings()
	rules = frappe._dict(frappe.db.get_value("Leave Type", leave_type, RULE_FIELDS, as_dict=True) or {})
	if leave_type == settings.el_leave_type:
		rules.custom_min_days_per_application = flt(rules.custom_min_days_per_application) or flt(
			settings.el_min_days
		)
		rules.custom_max_days_per_application = flt(rules.custom_max_days_per_application) or flt(
			settings.el_max_days
		)
	if leave_type == settings.dot_leave_type:
		rules.custom_allowed_gender = rules.custom_allowed_gender or settings.dot_allowed_gender
		rules.custom_max_days_per_month = flt(rules.custom_max_days_per_month) or flt(
			settings.dot_max_per_month
		)
	return rules


def _label(leave_type, settings) -> str:
	"""The name messages use: Earned / DOT Leave keep the names their settings messages always had."""
	if leave_type == settings.el_leave_type:
		return _("Earned Leave")
	if leave_type == settings.dot_leave_type:
		return _("DOT Leave")
	return _(leave_type)


# -- who may take it -------------------------------------------------------------------------------


def _check_gender(ctx):
	allowed = ctx.rules.custom_allowed_gender
	if allowed and frappe.db.get_value("Employee", ctx.doc.employee, "gender") != allowed:
		frappe.throw(_("{0} is only available to {1} employees.").format(ctx.label, _(allowed).lower()))


def is_permanent(employee: str, on_date) -> bool:
	"""Permanent on the date, by the settings' Permanent Employee Rule."""
	return _not_permanent_reason(employee, on_date) is None


def permanent_employment_types(settings=None) -> list[str]:
	settings = settings or get_settings()
	return _names(settings.permanent_employment_types or "Permanent")


def _not_permanent_reason(employee, on_date) -> str | None:
	"""Why the employee is not permanent on the date (the end of a sentence), or None."""
	settings = get_settings()
	if (settings.permanent_rule or CONFIRMATION_DATE) == EMPLOYMENT_TYPE:
		types = permanent_employment_types(settings)
		employment_type = frappe.db.get_value("Employee", employee, "employment_type")
		if not employment_type:
			return _("your employment type is not set. Contact HR.")
		if not _listed(employment_type, types):
			return _("your employment type is {0} (permanent: {1}).").format(
				_(employment_type), ", ".join(types)
			)
		return None
	confirmed = frappe.db.get_value("Employee", employee, "final_confirmation_date")
	if not confirmed:
		return _("your confirmation date is not set. Contact HR.")
	if getdate(confirmed) > getdate(on_date):
		return _("you are confirmed from {0}.").format(formatdate(confirmed))
	return None


def _check_permanent(ctx):
	if not cint(ctx.rules.custom_permanent_only):
		return
	reason = _not_permanent_reason(ctx.doc.employee, ctx.from_date)
	if reason:
		frappe.throw(_("{0} is only for permanent employees, and {1}").format(ctx.label, reason))


def _check_service(ctx):
	months = cint(ctx.rules.custom_min_service_months)
	if not months:
		return
	joined = frappe.db.get_value("Employee", ctx.doc.employee, "date_of_joining")
	if not joined:
		frappe.throw(
			_("{0} needs {1} months of service, and your date of joining is not set. Contact HR.").format(
				ctx.label, months
			)
		)
	eligible = getdate(add_months(joined, months))
	if ctx.from_date < eligible:
		frappe.throw(
			_("{0} needs {1} months of service. You can take it from {2}.").format(
				ctx.label, months, formatdate(eligible)
			)
		)


def in_notice(employee: str, from_date, to_date) -> bool:
	"""Serving notice on any day from from_date to to_date: a Resignation approved (or in Notice
	Period / Exit Clearance) whose resignation date to last working day covers one of those days."""
	from_date, to_date = getdate(from_date), getdate(to_date)
	for row in frappe.get_all(
		"Resignation",
		{"employee": employee, "status": ("in", NOTICE_STATUSES)},
		["resignation_date", "lwd"],
	):
		starts = getdate(row.resignation_date) if row.resignation_date else None
		ends = getdate(row.lwd) if row.lwd else None
		if (not starts or starts <= to_date) and (not ends or ends >= from_date):
			return True
	return False


def _check_notice_period(ctx):
	"""On once any Leave Type is marked Allowed in Notice Period: then only those types may be taken
	while serving notice."""
	if cint(ctx.rules.custom_allowed_in_notice):
		return
	allowed = frappe.get_all("Leave Type", {"custom_allowed_in_notice": 1}, pluck="name", order_by="name asc")
	if allowed and in_notice(ctx.doc.employee, ctx.from_date, ctx.to_date):
		frappe.throw(
			_("Only {0} can be taken while you are serving your notice period.").format(
				_(" or ").join(_(name) for name in allowed)
			)
		)


# -- when to apply ---------------------------------------------------------------------------------


def _timing_exempt(ctx) -> bool:
	"""HR recording leave for someone else: no backdate limit or minimum notice. Their own leave is
	held to the limits like anyone's (ruling LP-11)."""
	return hr_records_for_other(ctx.doc.employee)


def hr_records_for_other(employee) -> bool:
	"""True when the signed-in user has an HR role and `employee` is someone else."""
	if not set(TIMING_EXEMPT_ROLES) & set(frappe.get_roles()):
		return False
	return frappe.db.get_value("Employee", employee, "user_id") != frappe.session.user


def _check_min_notice(ctx):
	days = cint(ctx.rules.custom_min_notice_days)
	if days and date_diff(ctx.from_date, nowdate()) < days and not _timing_exempt(ctx):
		frappe.throw(
			_("{0} must be applied at least {1} days before the leave starts.").format(ctx.label, days)
		)


def _check_backdate(ctx):
	days = cint(ctx.rules.custom_backdate_limit_days)
	if days and date_diff(nowdate(), ctx.from_date) > days and not _timing_exempt(ctx):
		frappe.throw(
			_("{0} must be applied within {1} days of the leave date. This leave started on {2}.").format(
				ctx.label, days, formatdate(ctx.from_date)
			)
		)


# -- how much --------------------------------------------------------------------------------------


def _check_per_application(ctx):
	low = flt(ctx.rules.custom_min_days_per_application)
	high = flt(ctx.rules.custom_max_days_per_application)
	if low and high:
		if not low <= ctx.days <= high:
			frappe.throw(
				_("{0} must be between {1} and {2} days per application.").format(
					ctx.label, _num(low), _num(high)
				)
			)
	elif low and ctx.days < low:
		frappe.throw(_("{0} needs at least {1} days per application.").format(ctx.label, _num(low)))
	elif high and ctx.days > high:
		frappe.throw(_("{0} allows at most {1} days per application.").format(ctx.label, _num(high)))


def _check_attachment(ctx):
	over = flt(ctx.rules.custom_attachment_over_days)
	if not over or ctx.days <= over or ctx.doc.get("custom_supporting_document"):
		return
	if ctx.doc.name and frappe.db.exists(
		"File", {"attached_to_doctype": "Leave Application", "attached_to_name": ctx.doc.name}
	):
		return
	frappe.throw(
		_("{0} of more than {1} days needs a supporting document. Attach it and apply again.").format(
			ctx.label, _num(over)
		)
	)


def _others(doc, fields=None, **filters) -> list:
	"""The employee's other applications that count: not rejected or cancelled."""
	return frappe.get_all(
		"Leave Application",
		filters={
			"employee": doc.employee,
			"docstatus": ("<", 2),
			"status": ("not in", IGNORED_STATUSES),
			"name": ("!=", doc.name or ""),
			**filters,
		},
		fields=fields or ROW_FIELDS,
	)


def _periods(from_date, to_date, yearly):
	"""(period_start, period_end, slice_from, slice_to) for each calendar month (or year) touched."""
	start, end = getdate(from_date), getdate(to_date)
	while start <= end:
		if yearly:
			first, last = date(start.year, 1, 1), date(start.year, 12, 31)
		else:
			first = start.replace(day=1)
			last = getdate(add_days(add_months(first, 1), -1))
		yield first, last, start, min(last, end)
		start = getdate(add_days(last, 1))


def _check_period_cap(ctx, cap, yearly):
	"""Days of this type in each calendar month (or year) the leave touches, a half day counted in
	its own month, with this leave's own days in that period."""
	for first, last, slice_from, slice_to in _periods(ctx.from_date, ctx.to_date, yearly):
		others = _others(
			ctx.doc, leave_type=ctx.doc.leave_type, from_date=("<=", last), to_date=(">=", first)
		)
		taken = sum(_days_in_slice(row, first, last) for row in others)
		if taken + _days_in_slice(ctx.doc, slice_from, slice_to) <= cap:
			continue
		if yearly:
			msg = _("Only {0} day(s) of {1} are allowed per year ({2}); {3} already taken.")
			period = str(first.year)
		else:
			msg = _("Only {0} day(s) of {1} are allowed per month ({2}); {3} already taken.")
			period = f"{_(first.strftime('%B'))} {first.year}"
		frappe.throw(msg.format(_num(cap), ctx.label, period, _num(taken)))


def _check_per_month(ctx):
	cap = flt(ctx.rules.custom_max_days_per_month)
	if cap:
		_check_period_cap(ctx, cap, yearly=False)


def _check_per_year(ctx):
	cap = flt(ctx.rules.custom_max_days_per_year)
	if cap:
		_check_period_cap(ctx, cap, yearly=True)


def _check_per_service(ctx):
	times = cint(ctx.rules.custom_max_applications_per_service)
	if not times:
		return
	group = ctx.doc.get("custom_split_group")
	# the parts of one month-crossing request (custom_split_group) are one application
	taken = {
		row.custom_split_group or row.name
		for row in _others(ctx.doc, fields=["name", "custom_split_group"], leave_type=ctx.doc.leave_type)
		if not (group and row.custom_split_group == group)
	}
	if len(taken) >= times:
		frappe.throw(
			_(
				"{0} can be taken only {1} time(s) in your service, and you have already applied for it."
			).format(ctx.label, times)
		)


def _check_per_event(ctx):
	"""One life event: its first leave of this type and every one starting within the window after it."""
	cap = flt(ctx.rules.custom_max_days_per_event)
	window = cint(ctx.rules.custom_event_window_days)
	if not cap or not window:
		return
	rows = [(getdate(r.from_date), 0, _row_days(r)) for r in _others(ctx.doc, leave_type=ctx.doc.leave_type)]
	rows.append((ctx.from_date, 1, ctx.days))  # 1: this leave, after the others starting the same day
	rows.sort()
	event_start, events = None, []
	for starts, mine, days in rows:
		if event_start is None or date_diff(starts, event_start) > window:
			event_start = starts
			events.append({"mine": False, "days": 0})
		events[-1]["days"] += days
		events[-1]["mine"] = events[-1]["mine"] or bool(mine)
	total = next(e["days"] for e in events if e["mine"])
	if total > cap:
		frappe.throw(
			_(
				"{0} allows at most {1} days per event (leave starting within {2} days of the event's "
				"first leave). With this application it would be {3} days."
			).format(ctx.label, _num(cap), window, _num(total))
		)


def _row_days(row) -> float:
	return _days(row.employee, row.leave_type, row.from_date, row.to_date, row.half_day, row.half_day_date)


# -- next to other leave ---------------------------------------------------------------------------


def _check_no_club(ctx):
	"""Not next to another type of leave (on the working day before or after) unless that type is
	excepted. Checked both ways: this type's rule, and the rule of the leave next to it."""
	mine = _club_rule(ctx.rules.custom_no_club_except)
	if mine is None and not frappe.db.exists("Leave Type", {"custom_no_club_except": ("is", "set")}):
		return  # no leave type has the rule
	group = ctx.doc.get("custom_split_group")
	employee = ctx.doc.employee
	for day in (_working_day(employee, ctx.from_date, -1), _working_day(employee, ctx.to_date, 1)):
		if not day:
			continue
		for row in _others(
			ctx.doc,
			fields=["leave_type", "custom_split_group"],
			leave_type=("!=", ctx.doc.leave_type),
			from_date=("<=", day),
			to_date=(">=", day),
		):
			if group and row.custom_split_group == group:
				continue
			if mine is not None and not _listed(row.leave_type, mine):
				_refuse_club(ctx.label, row.leave_type, day, mine, ctx.label)
			theirs = _club_rule(frappe.db.get_value("Leave Type", row.leave_type, "custom_no_club_except"))
			if theirs is not None and not _listed(ctx.doc.leave_type, theirs):
				_refuse_club(ctx.label, row.leave_type, day, theirs, _(row.leave_type))


def _club_rule(value) -> list[str] | None:
	"""The leave types allowed next to a type: None = no rule; [] = none at all ("None")."""
	names = _names(value)
	if not names:
		return None
	return [name for name in names if name.casefold() != NO_EXCEPTION]


def _refuse_club(label, other, day, allowed, ruled):
	if not allowed:
		frappe.throw(
			_("{0} cannot be taken next to {1} on {2}: no other leave may be taken next to {3}.").format(
				label, _(other), formatdate(day), ruled
			)
		)
	frappe.throw(
		_("{0} cannot be taken next to {1} on {2}: only {3} may be taken next to {4}.").format(
			label, _(other), formatdate(day), _(" or ").join(_(a) for a in allowed), ruled
		)
	)


def _working_day(employee, day, step):
	"""The nearest working day before (step -1) or after (step 1) the day, skipping the holidays and
	week offs of the employee's Holiday List."""
	day = getdate(add_days(day, step))
	for _i in range(MAX_DAYS_OFF_IN_A_ROW):
		if day not in _off_days(employee, day):
			return day
		day = getdate(add_days(day, step))
	return None


def _names(value) -> list[str]:
	"""A comma (or line) separated list of names."""
	return [part.strip() for part in (value or "").replace("\n", ",").split(",") if part.strip()]


def _listed(name, names) -> bool:
	return (name or "").casefold() in {n.casefold() for n in names}
