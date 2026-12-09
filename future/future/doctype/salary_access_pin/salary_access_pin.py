from frappe.model.document import Document

from future.hr import salary_privacy as sp


class SalaryAccessPIN(Document):
	def validate(self):
		sp.validate_pin_record(self)

	def on_trash(self):
		sp.guard_pin_delete(self)
