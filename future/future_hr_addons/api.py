"""HR Addons: the desk area that gathers the HR doctypes this app adds (workspace and sidebar
"HR Addons", page hr-addons-dashboard). Every count is guarded by read permission on its doctype
and left out when the user cannot read it, so the page shows each person only their own queues."""

import frappe
from frappe import _
from frappe.permissions import get_valid_perms
from frappe.utils import add_days, nowdate

HR_ROLES = {"HR Manager", "HR User", "System Manager"}
PROFILE_REQUEST = "Employee Profile Request"
# roles every employee has: read through these alone does not make someone HR
SELF_SERVICE_ROLES = {"Employee", "Employee Self Service", "All", "Guest", "Desk User"}

RESIGNATION_CLOSED = ["Rejected", "Relieved"]
TENURE_PENDING = ["Open", "Pending HR Decision"]
APPRAISAL_IN_PROGRESS = ["Self Submitted", "Appraiser Submitted"]
MRF_CLOSED = ["Filled", "Rejected", "Cancelled"]
SALARY_LOG_DAYS = 7


def can_open_hr_addons(user=None):
	"""Apps-screen tile: HR Manager, HR User, System Manager, or anyone whose role (other than the
	self-service Employee role every staff member has) can read Employee Profile Requests."""
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if roles & HR_ROLES:
		return True
	staff_roles = list(roles - SELF_SERVICE_ROLES)
	if not staff_roles or not frappe.has_permission(PROFILE_REQUEST, "read", user=user):
		return False
	return any(
		p.get("read") and not p.get("permlevel")
		for p in get_valid_perms(PROFILE_REQUEST, user=user, roles=staff_roles)
	)


def _cards():
	"""(key, label, doctype, list filters). The same filters count the card and open its list."""
	since = add_days(nowdate(), -(SALARY_LOG_DAYS - 1))
	return [
		("profile_requests", _("Profile requests pending"), PROFILE_REQUEST, {"status": "Pending"}),
		("resignations", _("Open resignations"), "Resignation", {"status": ["not in", RESIGNATION_CLOSED]}),
		("tenure_reviews", _("Tenure reviews pending"), "Tenure Review", {"status": ["in", TENURE_PENDING]}),
		(
			"appraisals",
			_("Appraisals in progress"),
			"Performance Appraisal",
			{"status": ["in", APPRAISAL_IN_PROGRESS]},
		),
		("social_posts", _("Posts awaiting approval"), "Social Post", {"status": "Pending"}),
		("job_requisitions", _("Open MRFs"), "Job Requisition", {"status": ["not in", MRF_CLOSED]}),
		(
			"salary_access",
			_("Salary access, last {0} days").format(SALARY_LOG_DAYS),
			"Salary Access Log",
			{"creation": [">=", since]},
		),
	]


def _can_read(doctype):
	return bool(frappe.db.exists("DocType", doctype)) and bool(frappe.has_permission(doctype, "read"))


def _count(doctype, filters):
	rows = frappe.get_list(doctype, filters=filters, fields=[{"COUNT": "*", "as": "count"}])
	return int(rows[0]["count"]) if rows else 0


def _pending_acknowledgements():
	"""Active employees with a login who have not acknowledged the current version of a published,
	mandatory HR Policy (the same rule the Connect app gate uses), as employee-policy pairs."""
	return frappe.db.sql(
		"""select count(*) from `tabEmployee` e
		join `tabHR Policy` p on p.published = 1 and p.mandatory = 1
		where e.status = 'Active' and ifnull(e.user_id, '') != ''
		and not exists (
			select 1 from `tabPolicy Acknowledgement` a
			where a.policy = p.name and a.version = p.version and a.user = e.user_id
		)"""
	)[0][0]


def _check():
	if not can_open_hr_addons():
		frappe.throw(_("The HR Addons dashboard is for the HR team."), frappe.PermissionError)


@frappe.whitelist()
def get_counts():
	"""{key: {label, count, doctype, filters}} for each card the user can read; others are left out."""
	_check()
	out = {}
	for key, label, doctype, filters in _cards():
		if _can_read(doctype):
			out[key] = {
				"label": label,
				"count": _count(doctype, filters),
				"doctype": doctype,
				"filters": filters,
			}
	if _can_read("Policy Acknowledgement") and _can_read("HR Policy") and _can_read("Employee"):
		out["policy_acknowledgements"] = {
			"label": _("Policy acknowledgements pending"),
			"count": int(_pending_acknowledgements() or 0),
			"doctype": "HR Policy",
			"filters": {"published": 1, "mandatory": 1},
		}
	return out


# (doctype, title field, statuses that wait on HR)
WAITING = (
	(PROFILE_REQUEST, "employee_name", ["Pending"]),
	("Resignation", "employee_name", ["Submitted", "Under Review", "Pending Approval"]),
	("Tenure Review", "employee_name", ["Pending HR Decision"]),
	("Job Requisition", "designation", ["Pending", "Clarification Requested"]),
	("Social Post", "employee_name", ["Pending"]),
)


def _waiting(limit=10):
	rows = []
	for doctype, title, statuses in WAITING:
		if not _can_read(doctype):
			continue
		for r in frappe.get_list(
			doctype,
			filters={"status": ["in", statuses]},
			fields=["name", title, "status", "modified"],
			order_by="modified desc",
			limit_page_length=limit,
		):
			rows.append(
				{
					"doctype": doctype,
					"name": r.name,
					"title": r.get(title) or r.name,
					"status": r.status,
					"modified": r.modified,
				}
			)
	rows.sort(key=lambda r: r["modified"], reverse=True)
	return rows[:limit]


def _tenure_due(limit=10):
	if not _can_read("Tenure Review"):
		return None
	return frappe.get_list(
		"Tenure Review",
		filters={"status": ["in", TENURE_PENDING]},
		fields=["name", "employee_name", "review_type", "due_on", "status"],
		order_by="due_on asc",
		limit_page_length=limit,
	)


@frappe.whitelist()
def get_dashboard():
	return {"counts": get_counts(), "waiting": _waiting(), "tenure_due": _tenure_due(), "today": nowdate()}
