"""Desk wrappers of the appraisal flow's HR actions (Appraisal Cycle and Performance Appraisal forms).
Each checks HR and the feature switch through the flow itself."""

import frappe
from frappe.utils import cint

from future.hr.performance import flow, policy


@frappe.whitelist()
def create_scorecards(cycle: str) -> dict:
	frappe.get_doc("Appraisal Cycle", cycle).check_permission("write")
	result = flow.create_scorecards(cycle)
	flow._report(result)
	return result


@frappe.whitelist()
def form_state(name: str) -> dict:
	"""What the Performance Appraisal form offers the signed-in user."""
	doc = frappe.get_doc(flow.DOCTYPE, name)
	doc.check_permission("read")
	enabled = cint(policy.settings().performance_enabled)
	is_hr = enabled and policy.is_hr()
	status = doc.status
	return {
		"enabled": enabled,
		"send_back_employee": bool(is_hr and status in (flow.SELF_SUBMITTED, flow.APPRAISER_SUBMITTED)),
		"send_back_appraiser": bool(is_hr and status == flow.APPRAISER_SUBMITTED),
		"complete": bool(is_hr and status == flow.APPRAISER_SUBMITTED),
		"set_appraiser": bool(is_hr and status in (flow.NOT_STARTED, flow.SELF_SUBMITTED)),
	}


@frappe.whitelist(methods=["POST"])
def send_back(name: str, to: str, reason: str) -> None:
	flow.send_back(name, to, reason)


@frappe.whitelist(methods=["POST"])
def complete(name: str, remarks: str) -> None:
	flow.complete(name, remarks)


@frappe.whitelist(methods=["POST"])
def set_appraiser(name: str, employee: str) -> None:
	flow.set_appraiser(name, employee)
