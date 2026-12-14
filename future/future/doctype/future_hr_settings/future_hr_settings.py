import re

import frappe
from frappe import _
from frappe.model.document import Document


class FutureHRSettings(Document):
	def validate(self):
		self.validate_employee_id_series()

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
					_("Row {0}: ID Prefix must be letters (digits or - after the first letter), up to 10.").format(row.idx)
				)
			if not 3 <= (row.digits or 0) <= 8:
				frappe.throw(_("Row {0}: Digits must be between 3 and 8.").format(row.idx))
		prefixes = [row.prefix for row in self.employee_id_series]
		for prefix in prefixes:
			if any(other != prefix and other.startswith(prefix) for other in prefixes):
				frappe.throw(_("ID Prefix {0} is the start of another prefix; use distinct prefixes.").format(prefix))
