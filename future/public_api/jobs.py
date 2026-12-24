"""Public Job Openings API for the company website (no login).

The same openings as Future Connect's Job Openings (future.mobile.connect.jobs): published, status
Open and not past their closing date. Closing, unpublishing or deleting one in ERP removes it from
the website on its next call. Only public fields go out; salary only when the opening's
"Publish Salary Range" is ticked. 403 "Not enabled" while Future HR Settings > "Show Job Openings
on the website" is off.

	GET /api/method/future.public_api.jobs.list
	GET /api/method/future.public_api.jobs.get?name=HR-OPP-2026-0001
"""

import builtins
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.utils import cint, get_datetime, get_url, getdate, nowdate

from future.hr.performance.policy import settings

DOCTYPE = "Job Opening"
FIELDS = (
	"name",
	"job_title",
	"designation",
	"department",
	"employment_type",
	"location",
	"custom_work_location",
	"custom_qualification",
	"custom_experience",
	"vacancies",
	"posted_on",
	"closes_on",
	"route",
	"job_application_route",
	"publish_salary_range",
	"currency",
	"lower_range",
	"upper_range",
	"salary_per",
	"modified",
)


def _require_enabled():
	if not cint(settings().get("website_jobs_enabled")):
		frappe.throw(_("Not enabled"), frappe.PermissionError)


def _date(value):
	return str(getdate(value)) if value else None


def _row(row) -> dict:
	out = {
		"name": row.name,
		"title": row.job_title,
		"designation": row.designation,
		"department": row.department,
		"employment_type": row.employment_type,
		"location": row.custom_work_location or row.location,
		"qualification": row.custom_qualification,
		"experience": row.custom_experience,
		"vacancies": row.vacancies or None,
		"posted_on": _date(row.posted_on),
		"closes_on": _date(row.closes_on),
		"url": f"{get_url()}/{row.route}" if row.route else None,
		# HRMS's public application form (the same link as the Apply button on the job page)
		"apply_url": f"{get_url()}/{row.job_application_route or 'job_application'}/new?"
		+ urlencode({"job_title": row.name}),
		"updated_at": get_datetime(row.modified).isoformat(),
		"salary": None,
	}
	if row.publish_salary_range and (row.lower_range or row.upper_range):
		out["salary"] = {
			"currency": row.currency,
			"from": row.lower_range or None,
			"to": row.upper_range or None,
			"per": row.salary_per,
		}
	return out


def _is_open(row) -> bool:
	return bool(
		row.publish
		and row.status == "Open"
		and (not row.closes_on or getdate(row.closes_on) >= getdate(nowdate()))
	)


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: public, read-only, public fields only
def list() -> builtins.list[dict]:
	"""The open published openings, newest first."""
	_require_enabled()
	rows = frappe.get_all(
		DOCTYPE,
		filters={"publish": 1, "status": "Open"},
		or_filters=[["closes_on", "is", "not set"], ["closes_on", ">=", nowdate()]],
		fields=[*FIELDS],
		order_by="creation desc, name desc",
	)
	return [_row(row) for row in rows]


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep: public, read-only, public fields only
def get(name: str) -> dict:
	"""One opening with its description (HTML); 404 once it is closed, unpublished, expired or gone."""
	_require_enabled()
	row = frappe.db.get_value(DOCTYPE, name, [*FIELDS, "publish", "status", "description"], as_dict=True)
	if not row or not _is_open(row):
		frappe.throw(_("This opening is no longer available."), frappe.DoesNotExistError)
	return {**_row(row), "description": row.description}
