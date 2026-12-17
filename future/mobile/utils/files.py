"""Files the app hands back by URL (a referral's CV, an appraisal's report): the URL must be a private
File the caller uploaded, so that no one can attach, and so read through the document, another user's
private file."""

import frappe
from frappe import _


def own_private_file(file_url: str, attached_to: tuple[str, str] | None = None, message: str | None = None):
	"""The caller's own private File at file_url (name, file_name, file_size), else ValidationError.
	With attached_to (doctype, name) the File must also be unattached or attached to that document."""
	rows = frappe.get_all(
		"File",
		filters={"file_url": file_url, "owner": frappe.session.user, "is_private": 1},
		fields=["name", "file_name", "file_size", "attached_to_doctype", "attached_to_name"],
	)
	if attached_to:
		rows = [
			r
			for r in rows
			if not r.attached_to_doctype or (r.attached_to_doctype, r.attached_to_name) == tuple(attached_to)
		]
	if not rows:
		frappe.throw(message or _("Upload the file as a private file first."), frappe.ValidationError)
	return rows[0]
