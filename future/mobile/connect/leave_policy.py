"""Leave policy set-up and Earned Leave crediting.

`apply_policy_defaults` is the HR action behind the "Apply Policy Defaults" button on Future Connect
Settings: it fills the policy's default rules into the leave types the settings name (only where a
rule is blank), creates the Marriage / Bereavement / Paternity / Maternity leave types when missing,
and moves a few settings off their shipped defaults (a value HR changed is kept). Run it as a dry run
first: it then only says what it would change.

`credit_earned_leave` is the daily job (switch: el_auto_credit, off by default) that credits Earned
Leave on the first service anniversary and every 1 January."""

import json
from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, escape_html, flt, getdate, nowdate

from future.hr.consultant.policy import is_consultant
from future.mobile.connect import leave_rules
from future.mobile.connect.context import clear_settings_cache, get_settings

SETTINGS = "Future Connect Settings"
# Ruling LP-10: every (doctype, name, field) the action has applied, as JSON in this hidden settings
# field. A remembered entry is never filled again, even when HR has since cleared it to 0 / blank.
APPLIED_FIELD = "leave_policy_applied"
CREATED = "__created__"  # the field of the entry remembering that the action created a leave type
MANAGER_ROLES = ("HR Manager", "System Manager")
BACKDATE_LIMIT_DAYS = 5  # every policy leave type except Sick Leave
# the leave types the action creates: without an allocation the apps do not offer them
NEW_TYPE_ROLES = ("marriage", "bereavement", "paternity", "maternity")

# role -> (settings field naming the leave type, name used when it is blank, created when missing)
ROLES = {
	"cl": ("cl_leave_type", "Casual Leave", False),
	"sl": ("sl_leave_type", "Sick Leave", False),
	"el": ("el_leave_type", "Privilege Leave", False),
	"dot": ("dot_leave_type", "Dot Leave", False),
	"comp_off": ("comp_off_leave_type", "Compensatory Off", False),
	"lwp": ("lwp_leave_type", "Leave Without Pay", False),
	"marriage": ("marriage_leave_type", "Marriage Leave", True),
	"bereavement": ("bereavement_leave_type", "Bereavement Leave", True),
	"paternity": ("paternity_leave_type", "Paternity Leave", True),
	"maternity": ("maternity_leave_type", "Maternity Leave", True),
}

# Settings: field -> (policy value, the shipped defaults it replaces). A blank value or a shipped
# default is replaced; any other value was set by HR and is kept.
SETTINGS_DEFAULTS = {
	"el_max_days": (0, (7,)),  # ruling LP-5: 0 = no maximum per application
	"comp_off_valid_days": (90, (0, 60)),
	"regularisation_max_age_days": (3, (0,)),  # regularisation within 3 working days
}


def _policy(role, names) -> dict:
	"""The policy's default rules for a role's leave type (the design's defaults table)."""
	values = {
		# ruling LP-8: no minimum notice on CL (emergency CL is applied on return; backdate 5 covers it)
		"cl": {"custom_max_days_per_month": 2},
		# ruling LP-5: no attachment rule on Sick Leave until the apps can attach leave documents
		"sl": {"custom_allowed_in_notice": 1},
		"el": {
			"custom_permanent_only": 1,
			"custom_min_service_months": 12,
			"custom_min_days_per_application": 3,
			"custom_min_notice_days": 3,
			"is_carry_forward": 1,
			"maximum_carry_forwarded_leaves": 24,
		},
		"dot": {
			"custom_allowed_gender": "Female",
			"custom_permanent_only": 1,
			"custom_max_days_per_month": 1,
			"custom_no_club_except": names["sl"],
		},
		"comp_off": {"custom_allowed_in_notice": 1},
		"lwp": {"custom_max_days_per_year": 20},
		"marriage": {
			"custom_permanent_only": 1,
			"custom_max_days_per_application": 10,
			"custom_max_applications_per_service": 1,
			"custom_no_club_except": "None",  # ruling LP-7: next to no other leave
		},
		"bereavement": {
			"custom_permanent_only": 1,
			"custom_max_days_per_application": 5,
			"custom_max_days_per_event": 5,
			"custom_event_window_days": 30,
		},
		"paternity": {
			"custom_allowed_gender": "Male",
			"custom_permanent_only": 1,
			"custom_max_days_per_application": 7,
			"custom_max_days_per_event": 7,
			"custom_event_window_days": 120,
		},
		"maternity": {
			"custom_allowed_gender": "Female",
			"custom_permanent_only": 1,
			"custom_max_days_per_application": 182,  # ruling LP-15: 26 weeks
		},
	}[role]
	if role != "sl":  # Sick Leave: no backdate limit
		values["custom_backdate_limit_days"] = BACKDATE_LIMIT_DAYS
	return values


def _blank(value) -> bool:
	return value is None or value == "" or (isinstance(value, int | float) and not value)


@frappe.whitelist(methods=["POST"])
def apply_policy_defaults(dry_run=1) -> dict:
	"""Fill the leave policy's default rules in where they are blank and the action has not filled
	them before. As a dry run (the default) nothing changes and the result lists what would. Returns
	{dry_run, changes, kept, notes}; each change is {action, doctype, name, field, label, old, new};
	`kept` lists the defaults applied before that HR has since changed (kept as HR's value)."""
	frappe.only_for(MANAGER_ROLES)
	dry_run = bool(cint(dry_run))
	changes, kept, notes, work = _plan(get_settings())
	if changes and not dry_run:
		_apply(work, changes)
		_comment(changes, notes)
	return {"dry_run": dry_run, "changes": changes, "kept": kept, "notes": notes}


def applied_entries() -> set[tuple[str, str, str]]:
	"""The (doctype, name, field) entries the action has applied (ruling LP-10)."""
	raw = frappe.db.get_single_value(SETTINGS, APPLIED_FIELD) if _has_applied_field() else None
	try:
		return {tuple(entry) for entry in json.loads(raw or "[]")}
	except (TypeError, ValueError):
		return set()


def _has_applied_field() -> bool:
	return frappe.get_meta(SETTINGS).has_field(APPLIED_FIELD)


def _remember(changes):
	entries = applied_entries() | {(c["doctype"], c["name"], c["field"] or CREATED) for c in changes}
	frappe.db.set_single_value(SETTINGS, APPLIED_FIELD, json.dumps(sorted(entries)))


def _plan(settings):
	"""(changes, kept, notes, work): what the defaults would change, what HR changed after an earlier
	apply (kept), and how _apply makes the change."""
	names = {role: settings.get(field) or default for role, (field, default, _new) in ROLES.items()}
	applied = applied_entries()
	changes, kept, notes = [], [], []
	work = {"create": {}, "update": {}, "settings": {}}
	settings_meta, type_meta = frappe.get_meta(SETTINGS), frappe.get_meta("Leave Type")
	for role, name in names.items():
		field, _default, may_create = ROLES[role]
		values = _policy(role, names)
		if frappe.db.exists("Leave Type", name):
			current = frappe.db.get_value("Leave Type", name, list(values), as_dict=True)
			for f, v in values.items():
				if ("Leave Type", name, f) in applied and current.get(f) != v:
					kept.append(_kept("Leave Type", name, f, _(type_meta.get_label(f)), current.get(f), v))
			todo = {
				f: v
				for f, v in values.items()
				if _blank(current.get(f)) and ("Leave Type", name, f) not in applied
			}
			if todo:
				work["update"][name] = todo
		elif ("Leave Type", name, CREATED) in applied:
			# created by the action and since deleted by HR: not created again
			kept.append(_kept("Leave Type", name, None, _("Leave type (deleted)"), None, name))
			continue
		elif may_create:
			current, todo = {}, values
			work["create"][name] = values
			changes.append(_change("create", "Leave Type", name, None, _("New leave type"), None, name))
		else:
			notes.append(
				_(
					"Leave Type {0} ({1} in Future Connect Settings) does not exist: its defaults were skipped."
				).format(name, _(settings_meta.get_label(field)))
			)
			continue
		for f, v in todo.items():
			changes.append(
				_change("set", "Leave Type", name, f, _(type_meta.get_label(f)), current.get(f), v)
			)
	for field, (value, shipped) in SETTINGS_DEFAULTS.items():
		if not settings_meta.has_field(field):
			continue
		current = frappe.db.get_single_value(SETTINGS, field)
		if (SETTINGS, SETTINGS, field) in applied:
			if flt(current) != value:
				kept.append(
					_kept(SETTINGS, SETTINGS, field, _(settings_meta.get_label(field)), current, value)
				)
			continue
		blank = current is None or current == ""
		if not blank and flt(current) == value:
			continue
		if blank or flt(current) in shipped:
			work["settings"][field] = value
			changes.append(
				_change("set", SETTINGS, SETTINGS, field, _(settings_meta.get_label(field)), current, value)
			)
	notes.append(_permanent_note(settings))
	notes.append(
		_(
			"Allocate {0} (Leave Policy or Leave Allocation) — until then they are not offered in the apps."
		).format(" / ".join(names[role] for role in NEW_TYPE_ROLES))
	)
	notice = [c["name"] for c in changes if c["field"] == "custom_allowed_in_notice"]
	if notice:
		already = frappe.get_all("Leave Type", {"custom_allowed_in_notice": 1}, pluck="name")
		notes.append(
			_(
				"Ticking Allowed in Notice Period on {0} switches the notice-period rule on for every leave "
				"type: employees serving notice will then be able to apply only for {1}."
			).format(_(" and ").join(notice), _(" or ").join(sorted({*notice, *already})))
		)
	return changes, kept, notes, work


def permanent_counts(on_date=None) -> dict:
	"""Active employees permanent on the date (today) under each Permanent Employee Rule, and how
	many of them are female: {rule: {"total": n, "female": n}} (ruling LP-14)."""
	on_date = getdate(on_date or nowdate())
	by_rule = {
		leave_rules.CONFIRMATION_DATE: {"final_confirmation_date": ("<=", on_date)},
		leave_rules.EMPLOYMENT_TYPE: {"employment_type": ("in", leave_rules.permanent_employment_types())},
	}
	counts = {}
	for rule, filters in by_rule.items():
		filters = {"status": "Active", **filters}
		counts[rule] = {
			"total": frappe.db.count("Employee", filters),
			"female": frappe.db.count("Employee", {**filters, "gender": "Female"}),
		}
	return counts


def _permanent_note(settings) -> str:
	"""How many active employees each Permanent Employee Rule makes permanent today, so HR picks one."""
	counts = permanent_counts()
	by_date, by_type = counts[leave_rules.CONFIRMATION_DATE], counts[leave_rules.EMPLOYMENT_TYPE]
	return _(
		"Active employees permanent today: {0} under Confirmation Date ({1} female, for DOT Leave); "
		"{2} under Employment Type ({3}) ({4} female). The Permanent Employee Rule is now {5}."
	).format(
		by_date["total"],
		by_date["female"],
		by_type["total"],
		", ".join(leave_rules.permanent_employment_types(settings)),
		by_type["female"],
		_(settings.permanent_rule or leave_rules.CONFIRMATION_DATE),
	)


def _kept(doctype, name, field, label, value, policy) -> dict:
	"""A default applied before that HR has changed: kept as HR's value."""
	return {
		"doctype": doctype,
		"name": name,
		"field": field,
		"label": label,
		"value": value,
		"policy": policy,
		"status": _("kept (HR value)"),
	}


def _change(action, doctype, name, field, label, old, new) -> dict:
	return {
		"action": action,
		"doctype": doctype,
		"name": name,
		"field": field,
		"label": label,
		"old": old,
		"new": new,
	}


def _apply(work, changes):
	for name, values in work["create"].items():
		doc = frappe.new_doc("Leave Type")
		doc.update({"leave_type_name": name, "is_lwp": 0, **values})
		doc.insert(ignore_permissions=True)
	for name, values in work["update"].items():
		doc = frappe.get_doc("Leave Type", name)
		doc.update(values)
		doc.save(ignore_permissions=True)
	if work["settings"]:
		frappe.db.set_single_value(SETTINGS, work["settings"])
	if _has_applied_field():
		_remember(changes)
	clear_settings_cache()


def _comment(changes, notes):
	"""What was applied, on the settings' timeline."""
	lines = [
		_("Created leave type {0}").format(c["name"])
		if c["action"] == "create"
		else f"{c['name']}: {c['label']} {_shown(c['old'])} → {c['new']}"
		for c in changes
	]
	content = "<br>".join(escape_html(line) for line in [_("Applied leave policy defaults:"), *lines])
	if notes:
		content += "<br><br>" + "<br>".join(escape_html(note) for note in notes)
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Comment",
			"reference_doctype": SETTINGS,
			"reference_name": SETTINGS,
			"content": content,
		}
	).insert(ignore_permissions=True)


def _shown(value) -> str:
	return _("(blank)") if _blank(value) else str(value)


# -- Earned Leave crediting ------------------------------------------------------------------------

EL_TAG = "future-el-credit"  # in Leave Allocation.description: one credit per employee, year, reason
ANNIVERSARY, ANNUAL = "anniversary", "annual"
DAYS_PER_YEAR = 12
CATCH_UP_DAYS = 30  # ruling LP-9: a missed run is caught up within this many days


def credit_earned_leave(on_date=None) -> dict:
	"""Daily job. With el_auto_credit on, credit Earned Leave as policy 6.8 says:
	- on the first service anniversary (12 months from date_of_joining): one day for each month left
	  in that year, the anniversary month counted only if its day is on or before the joiner cutoff day;
	- every 1 January: 12 days to employees with 12 months of service that day (an anniversary on
	  1 January itself gets this credit only).
	Ruling LP-9: it catches up, crediting anniversaries and a 1 January that fell in the last
	CATCH_UP_DAYS days (today included), each from its own date. Idempotent: an employee already
	credited for that year and reason is skipped.
	Ruling LP-12: consultants are never credited, and a credit is given only to an employee permanent
	(leave_rules.is_permanent) on its date.
	Returns {created, skipped_no_joining_date, skipped_consultant, skipped_not_permanent}: the skips
	count employees with a credit due."""
	result = {"created": 0, "skipped_no_joining_date": 0, "skipped_consultant": 0, "skipped_not_permanent": 0}
	settings = get_settings()
	if not cint(settings.el_auto_credit):
		return result
	leave_type = settings.el_leave_type
	if not leave_type or not frappe.db.exists("Leave Type", leave_type):
		frappe.log_error(
			title="Earned Leave credit skipped",
			message=(
				f"Leave Type {leave_type!r} does not exist; nothing credited."
				if leave_type
				else "Earned Leave Type is blank in Future Connect Settings; nothing credited."
			),
		)
		return result
	today = getdate(on_date or nowdate())
	window_start = getdate(add_days(today, -CATCH_UP_DAYS))  # exclusive
	new_year = date(today.year, 1, 1)
	new_year_due = window_start < new_year <= today
	cutoff_day = cint(settings.joiner_cutoff_day)
	for row in frappe.get_all("Employee", filters={"status": "Active"}, fields=["name", "date_of_joining"]):
		if not row.date_of_joining:
			result["skipped_no_joining_date"] += 1
			continue
		anniversary = getdate(add_months(row.date_of_joining, 12))
		due = []  # (days, credit date, reason)
		if new_year_due and anniversary <= new_year:
			due.append((DAYS_PER_YEAR, new_year, ANNUAL))
		if window_start < anniversary <= today and (anniversary.month, anniversary.day) != (1, 1):
			months = anniversary_months(anniversary, cutoff_day)
			if months:
				due.append((months, anniversary, ANNIVERSARY))
		if not due:
			continue
		if is_consultant(row.name):
			result["skipped_consultant"] += 1
			continue
		permanent = [d for d in due if leave_rules.is_permanent(row.name, d[1])]
		if len(permanent) < len(due):
			result["skipped_not_permanent"] += 1
		for days, credit_date, reason in permanent:
			result["created"] += _credit(row.name, leave_type, days, credit_date, reason)
	_log_skips(result)
	return result


def _log_skips(result):
	if result["skipped_no_joining_date"] or result["skipped_consultant"] or result["skipped_not_permanent"]:
		frappe.logger("future.leave_policy").warning(
			"Earned Leave credit: active employees skipped: "
			f"{result['skipped_no_joining_date']} no date of joining, "
			f"{result['skipped_consultant']} consultant(s), "
			f"{result['skipped_not_permanent']} not permanent on the credit date."
		)


def anniversary_months(anniversary, cutoff_day) -> int:
	"""Months of the leave year from the anniversary on; its own month counts if its day is on or
	before the cutoff day (0 = always). Cutoff 15: 15 Jul -> 6, 1 May -> 8, 17 Dec -> 0."""
	anniversary = getdate(anniversary)
	months = 12 - anniversary.month
	if not cutoff_day or anniversary.day <= cutoff_day:
		months += 1
	return months


def _credit(employee, leave_type, days, from_date, reason) -> int:
	"""One allocation of `days` from from_date to the end of its year, unless already credited."""
	to_date = date(from_date.year, 12, 31)
	tag = f"{EL_TAG}:{reason}:{from_date.year}"
	if frappe.db.exists(
		"Leave Allocation",
		{
			"employee": employee,
			"leave_type": leave_type,
			"docstatus": ("!=", 2),
			"description": ("like", f"%[{tag}]%"),
		},
	):
		return 0
	savepoint = "earned_leave_credit"
	frappe.db.savepoint(savepoint)
	try:
		doc = frappe.get_doc(
			{
				"doctype": "Leave Allocation",
				"employee": employee,
				"leave_type": leave_type,
				"from_date": from_date,
				"to_date": to_date,
				"new_leaves_allocated": days,
				# the year's credit takes the unused days along, up to the type's carry-forward maximum
				"carry_forward": cint(frappe.db.get_value("Leave Type", leave_type, "is_carry_forward")),
				"description": f"Earned Leave credit ({reason} {from_date.year}) [{tag}]",
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()
	except Exception:  # noqa: BLE001 - one employee's failure is logged and does not stop the rest
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(
			title="Earned Leave credit failed",
			message=f"{employee} / {leave_type} / {from_date}\n\n{frappe.get_traceback()}",
		)
		return 0
	return 1
