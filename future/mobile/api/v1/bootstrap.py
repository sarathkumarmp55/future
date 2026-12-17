import frappe
from hrms.api import get_hr_settings, get_unread_notifications_count

from future.mobile.api.v1 import approvals
from future.mobile.connect.community import image_url
from future.mobile.push.relay import push_configured, push_site_id, user_tag
from future.mobile.utils.approvers import is_named_approver, shared_approver_lookups
from future.mobile.utils.session import get_session_employee

EMPLOYEE_FIELDS = ["name", "employee_name", "first_name", "designation", "department", "company", "image"]
# Additive keys (old app builds ignore them); the Me screen shows them.
CONTACT_FIELDS = ["cell_number", "company_email", "date_of_joining"]
# All the manager's fields the app may see: nothing else of theirs is read.
MANAGER_FIELDS = ["name", "employee_name", "designation"]


@frappe.whitelist(methods=["GET"])
def get() -> dict:
	"""Everything the app needs to render Home after sign-in."""
	user = frappe.session.user
	user_row = frappe.db.get_value("User", user, ["full_name", "language"], as_dict=True)
	hr_settings = get_hr_settings()
	# The shift segment and is_approver ask where the user is named as an approver: once each.
	with shared_approver_lookups():
		# {kind: count} for each kind the user has an Approvals segment for (D9), empty ones included.
		approvals_counts = approvals.counts()
		# Plan 2's meaning, for app builds already released (their Approvals tab lists leave only):
		# named as an approver somewhere, and the leave queue's length. Newer builds read
		# approvals_counts (one segment per key) and approvals_total.
		is_approver = is_named_approver(user)
		# Inside the block: the leave queue asks the same chain-approver question (connect.chain).
		leave_count = approvals_counts["leave"] if "leave" in approvals_counts else approvals.count("leave")
	return {
		"user": {"email": user, "full_name": user_row.full_name, "language": user_row.language},
		"employee": _employee(),
		"is_approver": is_approver,
		"approvals_count": leave_count,
		"approvals_counts": approvals_counts,
		"approvals_total": sum(approvals_counts.values()),
		"unread_notifications": get_unread_notifications_count(),
		"settings": {
			"allow_checkin": bool(hr_settings.allow_employee_checkin_from_mobile_app),
			"geolocation": bool(hr_settings.allow_geolocation_tracking),
		},
		"push": _push(user),
	}


def _push(user: str) -> dict:
	"""Plan 5 R8, R11: whether push is configured, and the opaque site and user tags a push's data
	carries (the app drops a tap meant for another company or user). Cached settings: no query."""
	if not push_configured():
		return {"available": False, "site": None, "user": None}
	site = push_site_id()
	return {"available": True, "site": site, "user": user_tag(site, user)}


def _employee() -> dict | None:
	name = get_session_employee(required=False)
	if not name:
		return None
	contact = [*CONTACT_FIELDS]
	if frappe.get_meta("Employee").has_field("custom_work_location"):
		contact.append("custom_work_location")
	employee = frappe.db.get_value("Employee", name, [*EMPLOYEE_FIELDS, *contact, "reports_to"], as_dict=True)
	# Site-relative (or the photo endpoint for a private file), like every other in-app image, so a
	# base-URL/host_name mismatch cannot blank the header avatar, ID card or profile photo.
	employee["image"] = image_url(name, employee.image)
	manager_id = employee.pop("reports_to")
	return {**employee, "reports_to": _manager(manager_id)}


def _manager(name: str | None) -> dict | None:
	"""The manager's name and designation only: db.get_value skips permission checks, so no read access to their record is needed."""
	if not name:
		return None
	manager = frappe.db.get_value("Employee", name, MANAGER_FIELDS, as_dict=True)
	return dict(manager) if manager else None
