import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, today

from future.hr.resignation import policy


class Resignation(Document):
	def validate(self):
		self.validate_dates()
		self._skip_reasons = []
		if self.is_new():
			self.validate_no_open_resignation()
			self.set_recommenders()

	def after_insert(self):
		for reason in self._skip_reasons:
			self.add_comment("Info", reason)

	def validate_dates(self):
		if getdate(self.resignation_date) > getdate(today()):
			frappe.throw(_("Resignation Date cannot be in the future."))
		if getdate(self.proposed_lwd) < getdate(self.resignation_date):
			frappe.throw(_("Proposed Last Working Day cannot be before the Resignation Date."))
		if self.lwd and getdate(self.lwd) < getdate(self.resignation_date):
			frappe.throw(_("Last Working Day cannot be before the Resignation Date."))

	def validate_no_open_resignation(self):
		existing = policy.open_resignation(self.employee)
		if existing:
			frappe.throw(_("An open resignation already exists: {0}").format(existing))

	def set_recommenders(self):
		"""On insert only: who recommends, and Skipped for a step that has nobody."""
		self.rm_user, self.hod_user, self._skip_reasons = policy.recommenders(self.employee)
		self.rm_recommendation = "Pending" if self.rm_user else "Skipped"
		self.hod_recommendation = "Pending" if self.hod_user else "Skipped"
