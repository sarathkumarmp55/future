from frappe.model.document import Document

from future.hr import salary_privacy as sp


class SalaryAccessLog(Document):
	def on_trash(self):
		sp.guard_log_delete(self)
