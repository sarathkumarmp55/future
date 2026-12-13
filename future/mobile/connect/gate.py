"""Server-enforced policy gate: while an employee has unacknowledged mandatory policies, every
Future Connect call except sign-in, profile, public, push and the policies endpoints is refused."""

import frappe
from frappe import _

from future.mobile.connect.context import get_settings
from future.mobile.exceptions import PoliciesPending

GATED_PREFIX = "future.mobile."
EXEMPT_PREFIXES = (
	"future.mobile.api.v1.auth.",
	"future.mobile.api.v1.profile.",
	"future.mobile.api.v1.public.",
	"future.mobile.connect.policies.",
	"future.mobile.api.v1.push.",
)
# future.mobile functions that desk JS calls: the desk is never gated
DESK_EXEMPT = frozenset({"future.mobile.connect.chain.decide_from_desk"})


def requested_method() -> str:
	"""The dotted method this request calls, the way Frappe resolves it, or ''."""
	cmd = frappe.form_dict.get("cmd")
	if cmd:
		return str(cmd)
	request = getattr(frappe.local, "request", None)
	if not request:
		return ""
	try:
		from frappe.api import API_URL_MAP

		_, arguments = API_URL_MAP.bind_to_environ(request.environ).match()
	except Exception:
		return ""
	return str(arguments.get("method") or "")


def is_gated_method(method: str) -> bool:
	return (
		method.startswith(GATED_PREFIX)
		and method not in DESK_EXEMPT
		and not method.startswith(EXEMPT_PREFIXES)
	)


def pending_policies(user: str | None = None) -> list[str]:
	"""Names of published mandatory policies whose current version the user has not acknowledged;
	always empty while policy_gate is off in Future Connect Settings.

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
	# with the gate switched off in settings nothing is pending, so the app never gates either
	if not get_settings().policy_gate:
		return []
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
