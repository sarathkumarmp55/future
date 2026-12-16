"""Read helper for the Tenure Review Desk form: what the signed-in user may do and what the form shows."""

import frappe
from frappe.utils import cint

from future.hr.tenure import flow, policy

HR_ROLES = ("HR Manager", "HR User")
# stored recommendation -> how it reads, per review type (display only)
LABELS = {
	"Probation": {"Recommended": "Recommended confirmation", "Not Recommended": "Recommended extension"},
	"Trainee": {"Recommended": "Recommended completion", "Not Recommended": "Recommended extension"},
	"Contract": {"Recommended": "Recommended renewal", "Not Recommended": "Recommended not to renew"},
}


def _has_role(*roles: str) -> bool:
	return bool(set(frappe.get_roles()) & set(roles))


def _visible_steps(doc, is_hr: bool) -> tuple[str, ...]:
	"""HR sees both steps; the HOD only the RM's; the RM neither (the recommendations are permlevel 1)."""
	if is_hr:
		return ("rm", "hod")
	if frappe.session.user == doc.hod_user:
		return ("rm",)
	return ()


@frappe.whitelist()
def form_state(name: str) -> dict:
	doc = frappe.get_doc("Tenure Review", name)
	doc.check_permission("read")
	is_own = frappe.db.get_value("Employee", doc.employee, "user_id") == frappe.session.user
	can_decide = _has_role("HR Manager") and not is_own and doc.status in flow.OPEN
	see_remarks = _has_role(*HR_ROLES) and not is_own
	labels = LABELS.get(doc.review_type, {})
	recommendations = []
	for step in _visible_steps(doc, see_remarks):
		value = doc.get(f"{step}_recommendation") or "Pending"
		recommendations.append(
			{
				"step": step,
				"user": doc.get(f"{step}_user") if see_remarks else None,
				"value_label": labels.get(value, value),
				"remark": (doc.get(f"{step}_remark") or "") if see_remarks else "",
			}
		)
	return {
		"can_decide": can_decide,
		"decisions": list(flow._valid_decisions(doc.review_type)) if can_decide else [],
		"needs_new_date": [policy.EXTEND[doc.review_type]],
		"show_employment_type": doc.review_type == "Trainee",
		"recommendations": recommendations,
	}


@frappe.whitelist()
def start_options(employee: str) -> list[str]:
	"""The review types HR can start for this employee now (the milestones that apply)."""
	if not _has_role("HR Manager"):
		frappe.throw(frappe._("Only an HR Manager can do this."), frappe.PermissionError)
	flow.require_enabled()
	return [m.review_type for m in policy.milestones(employee)]


def boot_session(bootinfo) -> None:
	"""The Employee form shows Trainee Period (months) only for these employment types, and the Start
	review buttons only while Tenure Reviews is on."""
	try:
		conf = policy.settings()
		bootinfo.tenure_trainee_types = conf.trainee_types
		bootinfo.tenure_enabled = 1 if cint(conf.tenure_enabled) else 0
	except Exception:  # noqa: BLE001 - never break the desk boot over a settings problem
		frappe.log_error(title="Tenure: could not read trainee types for boot")
		bootinfo.tenure_trainee_types = ["Trainee"]
		bootinfo.tenure_enabled = 0
