"""Employee Referral in the app: a form that sends a candidate and their CV to HR. The employee's name
and ID (referrer) and the date are filled in here. There is no list or read endpoint: employees do not
track referrals; HR reads them in Desk (Employee Referral). 403 "Not enabled" while referrals are off."""

import frappe
from frappe import _
from frappe.utils import cstr, nowdate

from future.hr.performance.policy import require_enabled
from future.hr.resignation import notify as base
from future.mobile.connect.context import connect_api, current_employee

FEATURE = "referrals"
MAX_CV_BYTES = 10 * 1024 * 1024


def _required(label: str, value) -> str:
	value = cstr(value).strip()
	if not value:
		frappe.throw(_("{0} is required.").format(label), frappe.ValidationError)
	return value


def _check_cv(cv_url: str) -> None:
	"""The CV must be the caller's own private PDF of at most 10 MB."""
	row = frappe.db.get_value(
		"File",
		{"file_url": cv_url, "owner": frappe.session.user, "is_private": 1},
		["name", "file_name", "file_size"],
		as_dict=True,
	)
	if not row:
		frappe.throw(_("Upload your CV as a private file first."), frappe.ValidationError)
	if not (row.file_name or cv_url).lower().endswith(".pdf"):
		frappe.throw(_("The CV must be a PDF."), frappe.ValidationError)
	if (row.file_size or 0) > MAX_CV_BYTES:
		frappe.throw(_("The CV must be 10 MB or smaller."), frappe.ValidationError)


@connect_api(methods=["POST"])
def create(
	candidate_name: str | None,
	applied_designation: str | None,
	preferred_location: str | None,
	cv_url: str | None,
) -> dict:
	"""Refer a candidate: all four are required; cv_url is a private PDF the caller uploaded."""
	require_enabled(FEATURE)
	employee = current_employee()
	candidate_name = _required(_("Candidate name"), candidate_name)
	applied_designation = _required(_("Applied designation"), applied_designation)
	preferred_location = _required(_("Preferred work location"), preferred_location)
	cv_url = _required(_("CV"), cv_url)
	_check_cv(cv_url)
	doc = frappe.get_doc(
		{
			"doctype": "Employee Referral",
			"first_name": candidate_name,
			"referrer": employee.name,
			"date": nowdate(),
			"status": "Pending",
			"resume": cv_url,
			"custom_applied_designation": applied_designation,
			"custom_preferred_location": preferred_location,
		}
	)
	# the caller is checked above; HR's own permissions (not the employee's) apply to reading it back
	doc.insert(ignore_permissions=True)
	base.notify(base.hr_users(), f"New referral: {candidate_name} for {applied_designation}", doc)
	return {"name": doc.name}
