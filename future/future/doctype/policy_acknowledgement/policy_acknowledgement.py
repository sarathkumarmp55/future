import frappe
from frappe import _
from frappe.model.document import Document


class PolicyAcknowledgement(Document):
	def validate(self):
		if frappe.db.exists(
			"Policy Acknowledgement",
			{"policy": self.policy, "version": self.version, "user": self.user, "name": ("!=", self.name)},
		):
			frappe.throw(_("Already acknowledged."), frappe.DuplicateEntryError)

	def on_trash(self):
		if frappe.session.user != "Administrator" and "System Manager" not in frappe.get_roles():
			frappe.throw(_("Acknowledgements cannot be deleted."), frappe.PermissionError)


def on_doctype_update():
	frappe.db.add_unique("Policy Acknowledgement", ["policy", "version", "user"], "unique_policy_version_user")
