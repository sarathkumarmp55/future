"""MRF (manpower requisition) in the app for the people who may raise one: the form's options, a
designation's JD and TAT, raising an MRF, the caller's own MRFs and answering HR's clarification.

The verifier and the director decide MRFs in Approvals (future.mobile.kinds.mrf). A requisition's dict
here is the approvals kind's detail (same keys: `clarifications`, `stage`, `verified_by_name`,
`director_name`, `can_verify`, `can_approve` included) plus `can_answer`. Writes go through
future.hr.mrf.flow, which checks the caller. 403 "Not enabled" while MRF is off."""

import frappe
from frappe import _
from frappe.utils import cint

from future.hr.goals import policy as scope
from future.hr.mrf import flow, permissions, policy
from future.hr.performance.policy import require_enabled
from future.mobile.connect.context import connect_api, current_employee
from future.mobile.kinds.base import date_str
from future.mobile.kinds.mrf import MrfKind

FEATURE = "mrf"
ROOT_DEPARTMENT = "All Departments"


@connect_api(methods=["GET"])
def options() -> dict:
	"""What the MRF form offers: the departments the caller may raise for, every designation with its TAT,
	the enabled work locations, the MRF types, and the active employees of those departments (whom a
	Replacement names)."""
	require_enabled(FEATURE)
	user = frappe.session.user
	departments = _departments(user)
	rows = policy.tat_rules()
	designations = []
	for name in frappe.get_all("Designation", pluck="name", order_by="name asc"):
		category, days = policy.tat_for(name, rows)
		designations.append({"name": name, "tat_category": category, "tat_days": days})
	return {
		"departments": departments,
		"designations": designations,
		"work_locations": frappe.get_all(
			"Work Location", filters={"enabled": 1}, pluck="name", order_by="name asc"
		),
		"types": list(policy.TYPES),
		"employees": (
			frappe.get_all(
				"Employee",
				filters={"status": scope.ACTIVE, "department": ("in", [d["name"] for d in departments])},
				fields=["name", "employee_name", "designation", "department"],
				order_by="employee_name asc, name asc",
			)
			if departments
			else []
		),
	}


@connect_api(methods=["GET"])
def jd(designation: str) -> dict:
	"""The designation's job description and TAT."""
	require_enabled(FEATURE)
	if not frappe.db.exists("Designation", designation):
		frappe.throw(_("Designation {0} not found.").format(designation), frappe.DoesNotExistError)
	category, days = policy.tat_for(designation)
	return {
		"designation": designation,
		"job_description": frappe.db.get_value("Designation", designation, "description") or None,
		"tat_category": category,
		"tat_days": days,
	}


@connect_api(methods=["POST"])
def create(values) -> dict:
	"""Raise an MRF (department, designation, no_of_positions, reason_for_requesting,
	custom_work_location, custom_mrf_type, custom_replacement_for, custom_expected_joining,
	custom_remarks); the flow checks the caller may raise for the department."""
	return get(flow.create(values))


@connect_api(methods=["GET"])
def mine() -> list[dict]:
	"""The MRFs the caller raised, newest first."""
	require_enabled(FEATURE)
	rows = frappe.get_all(
		flow.DOCTYPE,
		filters={"requested_by": current_employee().name},
		fields=[
			"name",
			"designation",
			"department",
			"no_of_positions",
			"status",
			"posting_date",
			"custom_work_location",
			"custom_mrf_type",
			"custom_tat_due",
		],
		order_by="creation desc, name desc",
	)
	open_questions = set(
		frappe.get_all(
			"MRF Clarification",
			filters={
				"parenttype": flow.DOCTYPE,
				"parentfield": "custom_clarification",
				"parent": ("in", [r.name for r in rows] or [""]),
				"answer": ("is", "not set"),
			},
			pluck="parent",
		)
	)
	return [
		{
			"name": r.name,
			"title": f"{r.designation} ({cint(r.no_of_positions)})",
			"designation": r.designation,
			"department": r.department,
			"no_of_positions": cint(r.no_of_positions),
			"mrf_status": r.status,
			"status": MrfKind().status(r),
			"posting_date": date_str(r.posting_date),
			"work_location": r.custom_work_location,
			"mrf_type": r.custom_mrf_type,
			"tat_due": date_str(r.custom_tat_due),
			"days_left": flow.days_left(r),
			"open_clarification": r.status == flow.CLARIFY and r.name in open_questions,
		}
		for r in rows
	]


@connect_api(methods=["GET"])
def get(name: str) -> dict:
	"""One MRF: the requester's own, its director's, or any for HR, System Managers and management;
	`stage`, `can_verify` and `can_approve` say what the caller may do now (the approve screen labels its
	primary action Verify or Approve from them)."""
	require_enabled(FEATURE)
	if not frappe.db.exists(flow.DOCTYPE, name):
		frappe.throw(_("Manpower requisition {0} not found.").format(name), frappe.DoesNotExistError)
	doc = frappe.get_doc(flow.DOCTYPE, name)
	if not permissions.can_view(doc):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	requester = permissions.requester_user(doc) == frappe.session.user
	return {
		**MrfKind().detail(doc, is_own=True),
		"can_answer": requester
		and doc.status == flow.CLARIFY
		and any(not row.answer for row in doc.custom_clarification),
	}


@connect_api(methods=["POST"])
def answer(name: str, answer: str) -> dict:
	"""The requester's answer to HR's open clarification; the MRF goes back to Pending."""
	flow.answer(name, answer)
	return get(name)


def _departments(user: str) -> list[dict]:
	"""The departments the caller may raise an MRF for (policy.can_raise), as {name, department_name}."""
	if policy.can_raise(user, ROOT_DEPARTMENT):  # management / the requester role: any department
		filters = {"name": ("!=", ROOT_DEPARTMENT), "disabled": 0}
	else:
		# an HOD's departments; a verifier role holder's HR department
		names = sorted(set(scope.hod_departments(user)) | set(policy.verifier_departments(user)))
		if not names:
			return []
		filters = {"name": ("in", names)}
	return frappe.get_all(
		"Department",
		filters=filters,
		fields=["name", "department_name"],
		order_by="department_name asc, name asc",
	)
