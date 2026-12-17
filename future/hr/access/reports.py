"""Employee Access report guard, chained inside Salary Privacy's run_report / export_report (which override
frappe.desk.query_report.run and export_query).

For a restricted user (settings.is_restricted):
- a report in the Employee Access Report table runs only with its employee filter set to an in-scope employee
  (own, or own + team when team_allowed). A missing filter is filled with the user's own employee when that
  is the only choice; otherwise the user must choose. A refused row, or a row whose filter the report does
  not have, is refused.
- any other report whose ref_doctype the permission hooks govern, or that belongs to the HRMS app, is
  refused. Reports on doctypes handled elsewhere (e.g. Goal Achievement) and non-HR reports are left alone.
Unrestricted users, and everyone while the switch is off, get the filters back untouched."""

import os
import re

import frappe
from frappe import _

from future.hr.access import scope
from future.hr.access.permissions import HRMS, _target
from future.hr.access.settings import is_restricted, report_rule

# Salary Privacy lets a restricted user run these for their own employee (spec §13 call 2)
OWN_SALARY_REPORTS = frozenset(("Employee CTC Break-up", "Income Tax Computation"))
MAX_REPORT_CHAIN = 10
# reports that enforce their own scope and have fixed columns (the guard leaves them alone)
SELF_SCOPED_REPORTS = frozenset(("My Team",))


def _refuse(message: str):
	frappe.throw(message, frappe.PermissionError, title=_("Employee Access"))


def _not_available():
	_refuse(_("This report is not available to you."))


def report_chain(report_name: str) -> list[frappe._dict]:
	"""The report and, for a Custom Report, every report it is built on down to the root (last). A chain
	that loops or runs deeper than MAX_REPORT_CHAIN is refused: frappe could not run it either."""
	chain: list[frappe._dict] = []
	name = report_name
	while name:
		if len(chain) >= MAX_REPORT_CHAIN or any(report.name == name for report in chain):
			_refuse(_("{0} is built on a loop of reports.").format(_(report_name)))
		report = frappe.db.get_value(
			"Report",
			name,
			["name", "ref_doctype", "module", "report_type", "reference_report", "is_standard", "javascript"],
			as_dict=True,
		)
		if not report:
			break
		chain.append(report)
		name = report.reference_report if report.report_type == "Custom Report" else None
	return chain


def _report(report_name: str) -> frappe._dict | None:
	"""The report's facts, with a Custom Report resolved to its root report."""
	chain = report_chain(report_name)
	return chain[-1] if chain else None


def report_has_filter(report: frappe._dict, fieldname: str) -> bool:
	"""Whether the report defines the filter: in its Report Filter rows, its own javascript, or the standard
	report's .js file. Cached for the request."""
	key = ("report_filter", report.name, fieldname)
	cache = scope.request_cache()
	if key not in cache:
		names = set(frappe.get_all("Report Filter", filters={"parent": report.name}, pluck="fieldname"))
		source = report.javascript or ""
		if report.is_standard == "Yes" and report.module:
			path = os.path.join(
				frappe.get_module_path(report.module),
				"report",
				frappe.scrub(report.name),
				f"{frappe.scrub(report.name)}.js",
			)
			if os.path.exists(path):
				with open(path) as js:
					source += js.read()
		pattern = rf"""["']?fieldname["']?\s*:\s*["']{re.escape(fieldname)}["']"""
		cache[key] = fieldname in names or bool(re.search(pattern, source))
	return cache[key]


def _rule(report_name: str, report: frappe._dict | None) -> frappe._dict | None:
	"""The report's Employee Access Report row (a Custom Report uses the row of the report it is built on)."""
	return report_rule(report_name) or (report_rule(report.name) if report else None)


def _employee_filter(report_name: str) -> str:
	rule = _rule(report_name, _report(report_name))
	return (rule.employee_filter or "").strip() if rule and not rule.refused else ""


def _hr_report(report: frappe._dict) -> bool:
	"""An unlisted report restricted users may not run: on a governed doctype, or from the HRMS app."""
	if report.name in SELF_SCOPED_REPORTS:
		return False
	if report.ref_doctype and frappe.db.exists("DocType", report.ref_doctype) and _target(report.ref_doctype):
		return True
	return frappe.local.module_app.get(frappe.scrub(report.module or "")) == HRMS


def governed(report_name: str) -> bool:
	"""Whether the guard acts on the report: listed in the settings, or an unlisted HR report."""
	report = _report(report_name)
	return bool(report) and bool(_rule(report_name, report) or _hr_report(report))


def guard(report_name: str, filters: dict) -> dict:
	"""The filters a restricted user may run the report with (the employee filled in when there is only one
	choice), or frappe.PermissionError. Unrestricted users get the same dict back."""
	user = frappe.session.user
	if not is_restricted(user):
		return filters
	report = _report(report_name)
	if not report:
		return filters  # frappe reports the missing report itself
	rule = _rule(report_name, report)
	if not rule:
		if _hr_report(report):
			_not_available()
		return filters
	# a copy: the caller's dict is never changed; a Prepared Report is never read by name (runs live)
	filters = dict(filters)
	filters.pop("prepared_report_name", None)
	field = (rule.employee_filter or "").strip()
	if rule.refused or not field or not report_has_filter(report, field):
		_not_available()

	team = bool(rule.team_allowed)
	value = filters.get(field)
	if not value:
		own = scope.own_employees(user)
		if len(own) == 1 and not (team and scope.team_employees(user)):
			filters[field] = own[0]
			return filters
		_refuse(_("Choose an employee to run {0}.").format(_(report_name)))
	values = value if isinstance(value, list | tuple) else [value]
	if not all(isinstance(v, str) and scope.in_scope(user, v, team) for v in values):
		_refuse(_("You cannot run {0} for this employee.").format(_(report_name)))
	return filters


def _as_dict(filters) -> dict:
	parsed = frappe.parse_json(filters) if isinstance(filters, str) else filters
	return dict(parsed or {})


def _stored_filters(report_name: str) -> dict:
	"""A Custom Report's saved filters (frappe's run swaps them in for the client's by default)."""
	report = frappe.db.get_value("Report", report_name, ["report_type", "json"], as_dict=True)
	if not report or report.report_type != "Custom Report":
		return {}
	stored = (frappe.parse_json(report.json or "{}") or {}).get("filters")
	return dict(stored) if isinstance(stored, dict) else {}


def self_scoped(report_name: str | None) -> bool:
	"""Whether the report is (or is a Custom Report built on) a self-scoped report with fixed columns."""
	report = _report(report_name) if report_name else None
	return bool(report) and report.name in SELF_SCOPED_REPORTS


def fixed_columns(report_name: str | None, custom_columns):
	"""custom_columns for run_report: dropped for a self-scoped report (its columns are fixed), whoever
	runs it. A Custom Report built on one is refused, since its stored columns would add fields."""
	if not self_scoped(report_name):
		return custom_columns
	if report_name not in SELF_SCOPED_REPORTS:
		_not_available()
	return None


def guard_run(report_name: str, filters, js_filters, are_default_filters):
	"""run_report's (filters, js_filters, run_live, are_default_filters). Untouched for unrestricted users and
	reports the guard does not govern. For a restricted user's governed report: a Custom Report's saved
	filters merged under the client's and the result guarded; run with are_default_filters=False, so frappe
	never swaps the saved filters back in after the guard; the employee filter dropped from js_filters,
	because frappe's link check would read the Employee record (own-only) where the guard has already
	decided the team member is in scope; and run live, never from a Prepared Report."""
	if not is_restricted(frappe.session.user) or not governed(report_name):
		return filters, js_filters, False, are_default_filters
	merged = {**_stored_filters(report_name), **_as_dict(filters)}
	guarded = guard(report_name, merged)
	field = _employee_filter(report_name)
	if field and js_filters:
		parsed = frappe.parse_json(js_filters) if isinstance(js_filters, str) else js_filters
		js_filters = [f for f in parsed or [] if (f or {}).get("fieldname") != field]
	return guarded, js_filters, True, False


def guard_export(form: dict) -> None:
	"""export_report: write the guarded filters back into the form before export_query copies it (and
	before any background job is queued; export_query never applies a Custom Report's saved filters).
	Untouched for unrestricted users and reports the guard does not govern."""
	if not is_restricted(frappe.session.user) or not governed(form.get("report_name")):
		return
	form["filters"] = frappe.as_json(
		guard(form.get("report_name"), _as_dict(form.get("filters"))), indent=None
	)


def own_salary_report(report_name: str, filters) -> bool:
	"""Whether a restricted user runs CTC Break-up / Income Tax Computation for their own employee (the
	filters are already guarded), which Salary Privacy then lets through."""
	report = _report(report_name)
	if not report or report.name not in OWN_SALARY_REPORTS or not is_restricted(frappe.session.user):
		return False
	field = _employee_filter(report_name)
	value = _as_dict(filters).get(field) if field else None
	return isinstance(value, str) and value in scope.own_employees(frappe.session.user)


def refuse_prepared_report(doc, method=None) -> None:
	"""Prepared Report before_insert: a restricted user's listed or HR report runs live only (spec §6.5), so
	make_prepared_report cannot run it in the background with filters the guard never saw."""
	if is_restricted(frappe.session.user) and governed(doc.report_name):
		_refuse(_("{0} runs live only. Reload the report and run it again.").format(_(doc.report_name)))


@frappe.whitelist()
def save_report(reference_report: str, report_name: str, columns: str | list, filters: str | list | dict):
	"""Overrides frappe.desk.query_report.save_report: a restricted user cannot save a Custom Report on a
	governed (listed, refused or HR) report, whose stored filters would otherwise outlive the guard."""
	from frappe.desk.query_report import save_report as original

	if self_scoped(reference_report):
		_not_available()
	if is_restricted(frappe.session.user):
		# frappe updates an existing Custom Report of that name instead of the reference: check both
		existing = frappe.db.exists(
			"Report", {"report_name": report_name, "is_standard": "No", "report_type": "Custom Report"}
		)
		if governed(reference_report) or (existing and governed(existing)):
			_not_available()
	return original(reference_report, report_name, columns, filters)
