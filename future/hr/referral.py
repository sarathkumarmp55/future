"""Employee Referral (HRMS) for Future Connect.

- Only HR (and System Managers) read or change a referral: HRMS lets every Employee read all of them,
  but the client wants no referral tracking for employees. Creating one stays open to employees.
- The referral from the app has no email (only the four fields the client asked for are mandatory),
  so HRMS's "one referral per email" check applies only when an email is given.
"""

import frappe
from hrms.hr.doctype.employee_referral.employee_referral import EmployeeReferral

from future.hr.performance import policy

DOCTYPE = "Employee Referral"


def _allowed(user: str) -> bool:
	return policy.is_hr(user) or "System Manager" in frappe.get_roles(user)


def query_conditions(user: str | None = None) -> str:
	return "" if _allowed(user or frappe.session.user) else "1=0"


def has_permission(doc, ptype=None, user=None, **kwargs):
	"""False for anyone but HR and System Managers on everything but creating (a controller can only
	deny, and True means no objection)."""
	user = user or frappe.session.user
	return ptype == "create" or _allowed(user)


class FutureEmployeeReferral(EmployeeReferral):
	def validate_unique_referral(self):
		if self.email:
			super().validate_unique_referral()
