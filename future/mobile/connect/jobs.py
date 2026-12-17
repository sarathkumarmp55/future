"""Job Openings in the app: the ERP Job Openings that are published, Open and not past their closing
date. Closing or unpublishing one in ERP removes it here at once. Read-only; every employee may read.
403 "Not enabled" while Job Openings is off."""

import builtins

import frappe
from frappe import _
from frappe.utils import get_url, getdate, nowdate

from future.hr.performance.policy import require_enabled
from future.mobile.connect.context import connect_api

FEATURE = "jobs"
DOCTYPE = "Job Opening"
FIELDS = (
	"name",
	"job_title",
	"designation",
	"department",
	"custom_work_location",
	"custom_qualification",
	"custom_experience",
	"closes_on",
	"route",
)


def _row(row) -> dict:
	return {
		"name": row.name,
		"title": row.job_title,
		"designation": row.designation,
		"department": row.department,
		"work_location": row.custom_work_location,
		"qualification": row.custom_qualification,
		"experience": row.custom_experience,
		"closes_on": str(getdate(row.closes_on)) if row.closes_on else None,
		"share_url": f"{get_url()}/{row.route}" if row.route else None,
	}


def _is_open(row) -> bool:
	return bool(
		row.publish
		and row.status == "Open"
		and (not row.closes_on or getdate(row.closes_on) >= getdate(nowdate()))
	)


@connect_api(methods=["GET"])
def list() -> builtins.list[dict]:
	"""The open published openings, newest first."""
	require_enabled(FEATURE)
	rows = frappe.get_all(
		DOCTYPE,
		filters={"publish": 1, "status": "Open"},
		or_filters=[["closes_on", "is", "not set"], ["closes_on", ">=", nowdate()]],
		fields=[*FIELDS],
		order_by="creation desc, name desc",
	)
	return [_row(row) for row in rows]


@connect_api(methods=["GET"])
def get(name: str) -> dict:
	"""One opening with its description (HTML) and vacancies; 404 once it is closed, unpublished or gone."""
	require_enabled(FEATURE)
	row = frappe.db.get_value(
		DOCTYPE, name, [*FIELDS, "publish", "status", "description", "vacancies"], as_dict=True
	)
	if not row or not _is_open(row):
		frappe.throw(_("This opening is no longer available."), frappe.DoesNotExistError)
	return {**_row(row), "description": row.description, "vacancies": row.vacancies or None}
