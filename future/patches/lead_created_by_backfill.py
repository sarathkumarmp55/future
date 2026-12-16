import frappe


def execute():
	"""Fill Lead "Created By" from the document owner for leads made before the field existed."""
	if not frappe.db.has_column("Lead", "custom_created_by"):
		return
	frappe.db.sql(
		"""update `tabLead` set custom_created_by = owner
		where ifnull(custom_created_by, '') = '' and ifnull(owner, '') != ''"""
	)
