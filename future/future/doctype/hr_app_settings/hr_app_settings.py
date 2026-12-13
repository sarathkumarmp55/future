import re
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.permissions import AUTOMATIC_ROLES

from future.mobile.push.relay import relay_url_allowed
from future.mobile.utils.approvers import clear_routing_admin_roles_cache
from future.mobile.utils.color import contrast_ratio
from future.mobile.utils.payslip_access import clear_payslip_admin_roles_cache

MIN_CONTRAST = 4.5
LIGHT_BACKGROUND = "#FFFFFF"
DARK_BACKGROUND = "#141417"
PUSH_KEY_RE = re.compile(r"[0-9a-fA-F]{64}")
# Sent as the X-Crenya-Site header and in every push's data.
# The relay accepts the same (relay/config.py); it also fits a push data value (at most 200).
PUSH_SITE_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
# Roles every user or every employee holds, and the approver roles (HRMS grants them to whoever
# is named an approver): listing one would let those users edit approver routing, i.e. choose
# who approves their own requests.
NOT_ROUTING_ADMIN_ROLES = {
	*AUTOMATIC_ROLES,
	"Employee",
	"Employee Self Service",
	"Leave Approver",
	"Expense Approver",
}


class HRAppSettings(Document):
	def validate(self):
		self._validate_routing_admin_roles()
		self._validate_payslip_admin_roles()
		self._validate_push()
		self.accent_light = (self.accent_light or "").strip() or None
		self.accent_dark = (self.accent_dark or "").strip() or None
		if bool(self.accent_light) != bool(self.accent_dark):
			frappe.throw(_("Set both light and dark accent colours, or neither."))
		if not self.accent_light:
			return
		self._check_contrast(
			self.accent_light, LIGHT_BACKGROUND, _("Accent (light)"), _("white", context="HR App Settings")
		)
		self._check_contrast(
			self.accent_dark,
			DARK_BACKGROUND,
			_("Accent (dark)"),
			_("the dark background", context="HR App Settings"),
		)

	def on_update(self):
		clear_routing_admin_roles_cache()
		clear_payslip_admin_roles_cache()

	def _validate_routing_admin_roles(self):
		for row in self.get("routing_admin_roles") or []:
			if row.role in NOT_ROUTING_ADMIN_ROLES:
				frappe.throw(
					_("{0} cannot be a routing admin role: too many users hold it.").format(_(row.role))
				)

	def _validate_payslip_admin_roles(self):
		"""The same roles are refused: listing one would show every employee's pay to all staff or
		to every approver."""
		for row in self.get("payslip_admin_roles") or []:
			if row.role in NOT_ROUTING_ADMIN_ROLES:
				frappe.throw(
					_("{0} cannot be a payslip admin role: too many users hold it.").format(_(row.role))
				)

	def _validate_push(self):
		"""The relay settings (Plan 5 R2, R8): all three or none; HTTPS only (plain http to this
		machine in developer mode). Messages never include the key."""
		self.push_relay_url = (self.push_relay_url or "").strip() or None
		self.push_site_id = (self.push_site_id or "").strip() or None
		key = (self.push_site_key or "").strip()
		self.push_site_key = key or None
		if not any((self.push_relay_url, self.push_site_id, key)):
			return
		if not all((self.push_relay_url, self.push_site_id, key)):
			frappe.throw(_("Set the push relay URL, site ID and site key, or none of them."))
		if not relay_url_allowed(self.push_relay_url):
			frappe.throw(_("The push relay URL must use HTTPS."))
		if not PUSH_SITE_ID_RE.fullmatch(self.push_site_id):
			frappe.throw(
				_(
					"The push site ID may contain only letters, digits, dots, hyphens and underscores, up to 64 characters."
				)
			)
		if not self.is_dummy_password(key):  # a new key was entered (the stored one shows as ****)
			if not PUSH_KEY_RE.fullmatch(key):
				frappe.throw(_("The push site key must be 64 hexadecimal characters."))
			self.push_site_key = key.lower()

	def _check_contrast(self, colour, background, label, background_name):
		try:
			ratio = contrast_ratio(colour, background)
		except ValueError:
			frappe.throw(_("Enter colours as #RRGGBB."), frappe.ValidationError)
		if ratio < MIN_CONTRAST:
			frappe.throw(
				_("{0} contrast against {1} is {2}:1; it must be at least {3}:1.").format(
					label, background_name, f"{ratio:.2f}", MIN_CONTRAST
				)
			)
