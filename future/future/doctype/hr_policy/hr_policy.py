import frappe
from frappe.model.document import Document


class HRPolicy(Document):
	def validate(self):
		# A changed document on a live policy must be re-acknowledged: bump the version for HR.
		if self.is_new() or not self.published or not self.has_value_changed("policy_file"):
			return
		before = self.get_doc_before_save()
		if before and before.policy_file and not self.has_value_changed("version"):
			self.version = (before.version or 1) + 1

	def on_update(self):
		from future.mobile.connect.gate import clear_pending_cache

		clear_pending_cache()


def query_conditions(user=None) -> str | None:
	"""Employees (anyone who is not HR / System Manager) see published policies only."""
	user = user or frappe.session.user
	if _is_hr(user):
		return None
	return "`tabHR Policy`.`published` = 1"


def has_permission(doc, ptype=None, user=None, **kwargs) -> bool:
	user = user or frappe.session.user
	if _is_hr(user):
		return True
	return bool(doc.get("published")) and ptype in (None, "read", "select", "print", "export")


def _is_hr(user: str) -> bool:
	return user == "Administrator" or bool({"HR Manager", "System Manager"} & set(frappe.get_roles(user)))
