import frappe
from frappe.model.document import Document

from future.hr import salary_privacy as sp


class SalaryPrivacySettings(Document):
	def validate(self):
		sp.validate_settings(self)

	def on_update(self):
		sp.settings_changed(self)
