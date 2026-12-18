"""Shared context for Future Connect endpoints: settings, the calling employee and the guard decorator."""

from functools import wraps

import frappe
from frappe import _

from future.mobile.utils.session import get_session_employee

EMPLOYEE_FIELDS = (
	"name",
	"employee_name",
	"user_id",
	"gender",
	"designation",
	"department",
	"company",
	"image",
	"reports_to",
)


def get_settings() -> frappe._dict:
	"""Future Connect Settings as a dict, read once per request."""
	cached = getattr(frappe.local, "connect_settings", None)
	if cached is None:
		cached = frappe.local.connect_settings = frappe._dict(
			frappe.get_cached_doc("Future Connect Settings").as_dict()
		)
	return cached


def clear_settings_cache():
	frappe.local.connect_settings = None


def current_employee(throw: bool = True) -> frappe._dict | None:
	"""The employee linked to the session user; the client never names one."""
	name = get_session_employee(required=False)
	if not name:
		if throw:
			frappe.throw(_("No employee linked to your login."), frappe.PermissionError)
		return None
	return frappe.db.get_value("Employee", name, list(EMPLOYEE_FIELDS), as_dict=True)


# Ruling LP-6: these roles record retroactive or same-day leave (and LWP) and late regularisations for
# others in Desk, so the timing limits (backdate, minimum notice, regularisation age) do not apply to
# that; LP-11: not to their own.
TIMING_EXEMPT_ROLES = ("HR Manager", "HR User", "System Manager")


def hr_records_for_other(employee) -> bool:
	"""True when the signed-in user has an HR role and `employee` is someone else."""
	if not set(TIMING_EXEMPT_ROLES) & set(frappe.get_roles()):
		return False
	return frappe.db.get_value("Employee", employee, "user_id") != frappe.session.user


def connect_api(fn=None, **whitelist_kwargs):
	"""frappe.whitelist() plus the employee guard: callers without an employee get a 403."""

	def decorate(func):
		@wraps(func)
		def guarded(*args, **kwargs):
			current_employee()
			return func(*args, **kwargs)

		return frappe.whitelist(**whitelist_kwargs)(guarded)

	return decorate(fn) if fn else decorate


APP_HEADER = "X-Future-App"


def client_app() -> str:
	"""Which app is calling: "ess" when the request carries `X-Future-App: ess` (Future ESS), else
	"connect" (Future Connect sends `connect`; 1.0.3 and older send nothing; no request at all, as in a
	background job, is "connect" too)."""
	request = getattr(frappe.local, "request", None)
	headers = getattr(request, "headers", None) if request else None
	value = headers.get(APP_HEADER) if headers is not None else None
	return "ess" if (value or "").strip().lower() == "ess" else "connect"


KINDS_HEADER = "X-Future-Kinds"


def client_kinds() -> frozenset[str]:
	"""The request kinds an app build asks for besides the ones every build knows: `X-Future-Kinds`, comma
	separated (e.g. `travel`). Released builds send none, so a newer kind never reaches their Approvals
	tabs (approvals.counts / dashboard)."""
	request = getattr(frappe.local, "request", None)
	headers = getattr(request, "headers", None) if request else None
	value = headers.get(KINDS_HEADER) if headers is not None else None
	return frozenset(k.strip().lower() for k in (value or "").split(",") if k.strip())
