"""A request to change fields of one's own Employee record (future.hr.access.profile). Made by
request_change and decided by profile.decide only: the status changes nowhere else."""

import frappe
from frappe import _
from frappe.model.document import Document


class EmployeeProfileRequest(Document):
	def validate(self):
		if self.flags.deciding:
			return
		before = None if self.is_new() else self.get_doc_before_save()
		previous = before.status if before else "Pending"
		if self.status != previous:
			frappe.throw(_("Use Approve or Reject to decide a profile change request."))
