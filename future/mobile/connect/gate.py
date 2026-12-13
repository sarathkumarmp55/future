"""Server-enforced policy gate: while an employee has unacknowledged mandatory policies, every
Future Connect call except sign-in, profile, public, push and the policies endpoints is refused."""

import frappe
from frappe import _

from future.mobile.connect.context import get_settings

GATED_PREFIX = "future.mobile."
EXEMPT_PREFIXES = (
	"future.mobile.api.v1.auth.",
	"future.mobile.api.v1.profile.",
	"future.mobile.api.v1.public.",
	"future.mobile.connect.policies.",
	"future.mobile.api.v1.push.",
)
METHOD_PATHS = ("/api/method/", "/api/v2/method/")


class PoliciesPending(frappe.PermissionError):
	"""Mandatory policies are waiting for the employee's acknowledgement."""

	http_status_code = 403


def requested_method() -> str:
	"""The dotted method this request calls, the way Frappe resolves it, or ''."""
	cmd = frappe.form_dict.get("cmd")
	if cmd:
		return str(cmd)
	request = getattr(frappe.local, "request", None)
	path = (getattr(request, "path", "") or "") if request else ""
	for prefix in METHOD_PATHS:
		if path.startswith(prefix):
			return path[len(prefix) :].strip("/")
	return ""


def is_gated_method(method: str) -> bool:
	return method.startswith(GATED_PREFIX) and not method.startswith(EXEMPT_PREFIXES)


def pending_policies(user: str | None = None) -> list[str]:
	"""Names of published mandatory policies whose current version the user has not acknowledged.

	Computed once per request and user; cleared by clear_pending_cache()."""
	user = user or frappe.session.user
	cache = getattr(frappe.local, "policy_pending", None)
	if cache is None:
		cache = frappe.local.policy_pending = {}
	if user not in cache:
		cache[user] = _compute_pending(user)
	return cache[user]


def clear_pending_cache():
	frappe.local.policy_pending = None


def _compute_pending(user: str) -> list[str]:
	if user in ("Guest", "Administrator") or not frappe.db.exists(
		"Employee", {"user_id": user, "status": "Active"}
	):
		return []
	return frappe.db.sql_list(
		"""select p.name from `tabHR Policy` p
		where p.published = 1 and p.mandatory = 1
		and not exists (
			select 1 from `tabPolicy Acknowledgement` a
			where a.policy = p.name and a.version = p.version and a.user = %s
		)
		order by p.name""",
		user,
	)


def before_request():
	method = requested_method()
	if not method or not is_gated_method(method):
		return
	if frappe.session.user in ("Guest", "Administrator"):
		return
	if not get_settings().policy_gate:
		return
	if pending_policies():
		raise PoliciesPending(_("Please read and acknowledge the pending company policies to continue."))
