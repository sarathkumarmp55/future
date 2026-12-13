import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime


class InstitutionUpdate(Document):
	def validate(self):
		# Stamped the first time it is published; unpublishing and republishing keeps the date.
		if self.published and not self.published_on:
			self.published_on = now_datetime()
