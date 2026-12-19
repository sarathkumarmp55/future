"""Who acts on an MRF and who sees it.

A Pending requisition is at a stage (Job Requisition.custom_stage; blank, as on one Pending before the
stages existed, means Verification):
- Verification: a holder of the verifier role (Future HR Settings `mrf_verifier_role`, "HR Manager"
  until set) verifies (or, with Director approval off, approves), asks a clarification or rejects.
- Director Approval: the director stored on the requisition when it entered the stage
  (custom_director, policy.director_for); when none was found, any holder of the management role.
Nobody acts on a requisition they raised. The requester answers clarifications and sees their own
requisitions; HR (HR Manager, HR User), System Managers and management see all, a director the ones
stored for them. A System Manager is not an approver by role. Desk access stays HRMS's role rules, plus
a share of the requisition with its director while it waits for them (future.hr.mrf.flow.on_update);
the app's reads and the flow's writes check these rules and save with ignore_permissions."""

import frappe
from frappe import _

from future.hr.mrf import policy
from future.hr.performance import policy as base

DECIDER_ROLE = "HR Manager"  # the verifier role until Future HR Settings names another
VERIFICATION = "Verification"
DIRECTOR = "Director Approval"
STAGES = (VERIFICATION, DIRECTOR)
PENDING = "Pending"
EXCLUDED = ("Administrator", "Guest")


def requester_user(doc) -> str | None:
	"""The user of the Employee who raised the requisition."""
	employee = doc.get("requested_by")
	return (employee and frappe.db.get_value("Employee", employee, "user_id")) or None


def is_own(doc, user: str | None = None) -> bool:
	"""`user` raised the requisition: its requester's user; at Director Approval (the director, or the
	management fallback) also whoever created it. At Verification the creator may verify (HR entering a
	HOD's MRF in Desk): requested_by is fixed once raised and the Director still follows."""
	user = user or frappe.session.user
	if user == requester_user(doc):
		return True
	return stage(doc) == DIRECTOR and user == doc.get("owner")


def stage(doc) -> str:
	"""The requisition's stage; blank is Verification (it can never skip to the Director)."""
	value = doc.get("custom_stage")
	return value if value in STAGES else VERIFICATION


def is_verifier(user: str | None = None) -> bool:
	return policy.verifier_role() in frappe.get_roles(user or frappe.session.user)


def role_users(role: str | None) -> list[str]:
	"""Enabled users holding the role, minus Administrator and Guest."""
	if not role:
		return []
	users = frappe.get_all(
		"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent", distinct=True
	)
	users = [u for u in users if u not in EXCLUDED]
	if not users:
		return []
	return frappe.get_all(
		"User", filters={"name": ("in", users), "enabled": 1}, pluck="name", order_by="name"
	)


def is_director(doc, user: str | None = None) -> bool:
	"""The requisition's stored director; with none stored, any management-role holder but the one who
	verified it (one person never does both stages)."""
	user = user or frappe.session.user
	if doc.get("custom_director"):
		return user == doc.get("custom_director")
	return user != doc.get("custom_verified_by") and base.is_management(user)


def director_users(doc) -> list[str]:
	"""Who approves at Director Approval, the requester left out (and, with no director stored, whoever
	verified it)."""
	if doc.get("custom_director"):
		users = [doc.get("custom_director")]
	else:
		verifier = doc.get("custom_verified_by")
		users = [u for u in role_users(base.settings().performance_management_role) if u != verifier]
	return [u for u in users if not is_own(doc, u) and u not in EXCLUDED]


def actors(doc) -> list[str]:
	"""Who acts at the requisition's stage (for notifications), the requester left out."""
	if stage(doc) == DIRECTOR:
		return director_users(doc)
	return [u for u in role_users(policy.verifier_role()) if not is_own(doc, u)]


def is_stage_actor(doc, user: str | None = None) -> bool:
	"""`user` acts at the requisition's current stage (whatever its status), and did not raise it."""
	user = user or frappe.session.user
	if not user or is_own(doc, user):
		return False
	if stage(doc) == DIRECTOR:
		return is_director(doc, user)
	return is_verifier(user)


def can_verify(doc, user: str | None = None) -> bool:
	return doc.get("status") == PENDING and stage(doc) == VERIFICATION and is_stage_actor(doc, user)


def can_approve(doc, user: str | None = None) -> bool:
	return doc.get("status") == PENDING and stage(doc) == DIRECTOR and is_stage_actor(doc, user)


def can_decide(doc, user: str | None = None) -> bool:
	"""The current stage's action (Verify or Approve) is the user's."""
	return can_verify(doc, user) or can_approve(doc, user)


def require_actor(doc) -> None:
	"""PermissionError unless the session user acts at the requisition's stage."""
	user = frappe.session.user
	if is_own(doc, user):
		frappe.throw(_("You cannot decide your own request."), frappe.PermissionError)
	if is_stage_actor(doc, user):
		return
	if stage(doc) == DIRECTOR:
		frappe.throw(_("This requisition is waiting for the Director's approval."), frappe.PermissionError)
	frappe.throw(
		_("Only a {0} can verify a manpower requisition.").format(_(policy.verifier_role())),
		frappe.PermissionError,
	)


def is_decider(user: str | None = None) -> bool:
	"""The user may have MRFs to act on: a verifier role holder, a department's director, or the
	director (stored, or any management holder when none is) of a requisition waiting at Director
	Approval, not their own."""
	user = user or frappe.session.user
	if is_verifier(user):
		return True
	if frappe.get_meta("Department").has_field("custom_director") and frappe.db.exists(
		"Department", {"custom_director": user}
	):
		return True
	own = frappe.get_all("Employee", filters={"user_id": user}, pluck="name") or [""]
	waiting = {
		"status": PENDING,
		"custom_stage": DIRECTOR,
		"requested_by": ("not in", own),
		"owner": ("!=", user),
	}
	if frappe.db.exists("Job Requisition", {**waiting, "custom_director": user}):
		return True
	return base.is_management(user) and bool(
		frappe.db.exists("Job Requisition", {**waiting, "custom_director": ("is", "not set")})
	)


def can_view(doc, user: str | None = None) -> bool:
	user = user or frappe.session.user
	if base.is_hr(user) or base.is_management(user) or "System Manager" in frappe.get_roles(user):
		return True
	return user in (requester_user(doc), doc.get("custom_director"))
