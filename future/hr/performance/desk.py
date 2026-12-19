"""Desk wrappers of the appraisal flow's HR actions (Appraisal Cycle and Performance Appraisal forms).
Each checks HR and the feature switch through the flow itself."""

import frappe
from frappe.utils import cint

from future.hr.performance import flow, policy


@frappe.whitelist(methods=["POST"])
def create_scorecards(cycle: str) -> None:
	"""Queued: the result reaches the caller on screen when the job is done."""
	frappe.get_doc("Appraisal Cycle", cycle).check_permission("write")
	flow.queue_scorecards(cycle)


def boot_session(bootinfo) -> None:
	"""The Desk buttons of Performance (Appraisal Cycle "Create Scorecards") and Goals (Goal "Refresh",
	"Calculated from") show only while the feature is switched on."""
	try:
		conf = policy.settings()
		bootinfo.performance_enabled = 1 if cint(conf.performance_enabled) else 0
		bootinfo.goals_enabled = 1 if cint(conf.goals_enabled) else 0
		bootinfo.goal_amber_gap = cint(conf.goal_amber_gap) if conf.goal_amber_gap not in (None, "") else 20
	except Exception:  # noqa: BLE001 - never break the desk boot over a settings problem
		frappe.log_error(title="Performance: could not read the feature switches for boot")
		bootinfo.performance_enabled = bootinfo.goals_enabled = 0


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
