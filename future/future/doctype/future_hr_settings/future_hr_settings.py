import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, today


class FutureHRSettings(Document):
	def validate(self):
		self.validate_consultant_group()
		self.validate_employee_id_series()
		self.default_tenure_start()
		self.validate_appraisal_weight()
		self.validate_goal_reminder_day()
		self.validate_mrf_tat_rules()
		self.validate_access_rules()
		self.validate_profile_field_lists()
		self.validate_access_switch_off()
		self.keep_access_switch_state()
		self.keep_travel_defaults_applied()

	def validate_consultant_group(self):
		"""Employee Group is a Select: any other value would match nobody, empty the fee run and block MCO."""
		options = [
			o
			for o in (frappe.get_meta("Employee").get_field("custom_payroll_group").options or "").split("\n")
			if o
		]
		if self.consultant_payroll_group and self.consultant_payroll_group not in options:
			frappe.throw(
				_("Consultant Group must be one of the Employee Groups: {0}.").format(", ".join(options))
			)

	def default_tenure_start(self):
		"""Turning Tenure Reviews on without a start date means "from today": an empty date must never
		mean "no cut-off", which would raise a review for every past milestone."""
		if self.tenure_enabled and not self.tenure_start_from:
			self.tenure_start_from = today()

	def on_update(self):
		from future.hr.access.settings import clear_cache

		clear_cache()
		from future.hr.travel import engine

		engine.clear_cache()
		if self.has_value_changed("performance_management_role"):
			from future.hr.performance.policy import ensure_management_access

			ensure_management_access(self.performance_management_role)

	def validate_appraisal_weight(self):
		if not 0 <= flt(self.appraisal_quantitative_weight) <= 100:
			frappe.throw(_("Quantitative Weight in Overall must be between 0 and 100."))

	def validate_goal_reminder_day(self):
		"""1 to 28 (every month has the day), or 0: off."""
		if not 0 <= cint(self.goal_update_reminder_day) <= 28:
			frappe.throw(_("Goal Update Reminder Day must be between 1 and 28, or 0 to turn it off."))

	def validate_mrf_tat_rules(self):
		from future.hr.mrf.policy import validate_tat_rules

		validate_tat_rules(self.get("mrf_tat_rules") or [])

	def validate_access_rules(self):
		"""Employee Access rules must name fields their DocType has: a wrong name would narrow nobody (or
		everybody) silently."""
		from future.hr.access.settings import missing_rule_fields

		for row in self.get("access_rules") or []:
			if row.handled_elsewhere:
				continue
			for key in missing_rule_fields(row):
				frappe.throw(
					_("Access Rules row {0}: {1} has no field {2} ({3}).").format(
						row.idx, row.ref_doctype, frappe.bold(row.get(key)), row.meta.get_label(key)
					)
				)

	def validate_profile_field_lists(self):
		"""Self-edit fields and the profile request blocklist: one Employee fieldname per line, stored
		stripped and lowercased; a name Employee lacks would allow or block nothing, silently."""
		from future.hr.access.settings import _lines, unknown_employee_fields

		for fieldname in ("employee_self_edit_fields", "profile_request_blocklist"):
			value = self.get(fieldname)
			if not value:
				continue
			unknown = unknown_employee_fields(value)
			if unknown:
				frappe.throw(
					_("{0}: Employee has no field {1}.").format(
						self.meta.get_label(fieldname), ", ".join(frappe.bold(f) for f in unknown)
					)
				)
			self.set(fieldname, "\n".join(_lines(value)))

	def validate_access_switch_off(self):
		"""After Switch to scope rules, restricted users have no self User Permissions: turning the rules off
		then would open more than today. Restore User Permissions first (it clears the flag)."""
		if self.employee_access_enabled or not self.has_value_changed("employee_access_enabled"):
			return
		# the DB value: the flag is read-only, never trusted from the submitted form
		if frappe.utils.cint(frappe.db.get_single_value(self.doctype, "employee_access_scope_active")):
			frappe.throw(_("Press 'Restore User Permissions' before turning Employee Access off."))

	def keep_access_switch_state(self):
		"""The scope flag and state belong to Switch to scope rules / Restore (future.hr.access.switch): a form
		save, stale or forged, keeps the stored values."""
		for fieldname in ("employee_access_scope_active", "employee_access_scope_state"):
			self.set(fieldname, frappe.db.get_single_value(self.doctype, fieldname))

	def keep_travel_defaults_applied(self):
		"""What Apply Travel Defaults applied belongs to that action (future.hr.travel.defaults): a form save
		keeps the stored list."""
		from future.hr.travel.defaults import APPLIED_FIELD

		self.set(APPLIED_FIELD, frappe.db.get_single_value(self.doctype, APPLIED_FIELD))

	def validate_employee_id_series(self):
		groups = set()
		for row in self.employee_id_series:
			row.payroll_group = (row.payroll_group or "").strip()
			row.prefix = (row.prefix or "").strip().upper()
			if row.payroll_group in groups:
				frappe.throw(_("Row {0}: Group {1} is listed twice.").format(row.idx, row.payroll_group))
			groups.add(row.payroll_group)
			if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,9}", row.prefix):
				frappe.throw(
					_(
						"Row {0}: ID Prefix must be letters (digits or - after the first letter), up to 10."
					).format(row.idx)
				)
			if not 3 <= (row.digits or 0) <= 8:
				frappe.throw(_("Row {0}: Digits must be between 3 and 8.").format(row.idx))
		prefixes = [row.prefix for row in self.employee_id_series]
		for prefix in prefixes:
			if any(other != prefix and other.startswith(prefix) for other in prefixes):
				frappe.throw(
					_("ID Prefix {0} is the start of another prefix; use distinct prefixes.").format(prefix)
				)
