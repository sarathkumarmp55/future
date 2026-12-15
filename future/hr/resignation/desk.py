"""Read helper for the Resignation Desk form: what the signed-in user may do, and what the form shows."""

import frappe

from future.hr.resignation import exit as rexit
from future.hr.resignation import flow, policy

PREVIEW_STATUSES = ("Under Review", "Pending Approval")


@frappe.whitelist()
def form_state(name: str) -> dict:
	doc = frappe.get_doc("Resignation", name)
	doc.check_permission("read")
	is_own = flow._employee_user(doc) == frappe.session.user
	can_hr = flow._has_role(*flow.HR_ROLES) and not is_own
	can_manager = flow._has_role("HR Manager") and not is_own
	preview = None
	if can_hr and doc.status in PREVIEW_STATUSES:
		days = policy.notice_days_for(doc.employee)
		preview = {
			"policy_notice_days": days,
			"notice_days": days,
			"lwd": policy.calc_lwd(doc.resignation_date, days),
		}
	# what Mark Relieved will warn about, shown in its confirm before the change that cannot be undone
	warnings = rexit.relieve_warnings(doc) if can_manager and doc.status == "Exit Clearance" else []
	return {
		"can_hr": can_hr,
		"can_manager": can_manager,
		"is_own": is_own,
		"clearance_tasks": rexit._tasks(doc) if flow._has_role(*flow.HR_ROLES) else [],
		"preview": preview,
		"warnings_preview": warnings,
		# the linked separation was cancelled and nothing replaced it: Start Exit Clearance runs again
		"can_restart_clearance": can_hr and rexit.needs_new_separation(doc),
	}
