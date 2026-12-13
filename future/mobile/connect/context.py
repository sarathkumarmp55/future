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


def connect_api(fn=None, **whitelist_kwargs):
	"""frappe.whitelist() plus the employee guard: callers without an employee get a 403."""

	def decorate(func):
		@wraps(func)
		def guarded(*args, **kwargs):
			current_employee()
			return func(*args, **kwargs)

		return frappe.whitelist(**whitelist_kwargs)(guarded)

	return decorate(fn) if fn else decorate
