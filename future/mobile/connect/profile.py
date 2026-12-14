"""Own documents on the employee record (offer letter, contracts...) for Future Connect."""

import frappe
from frappe import _

from future.mobile.connect.context import connect_api, current_employee

FIELDS = ["name", "file_name", "file_type", "file_size", "creation"]


@connect_api(methods=["GET"])
def documents() -> list[dict]:
	"""Files on the caller's own Employee record that HR ticked "Show in app", newest first."""
	employee = current_employee()
	return frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Employee", "attached_to_name": employee.name, "show_in_app": 1},
		fields=FIELDS,
		order_by="creation desc, name desc",
	)


@connect_api(methods=["GET"])
def document(file: str):
	"""One of the caller's own documents as a download. Looked up by File name, never by path;
	anything not attached to the caller's own Employee, not ticked "Show in app", or missing is the
	same PermissionError."""
	employee = current_employee()
	denied = _("You cannot view this document.")
	if not isinstance(file, str) or not file:
		frappe.throw(denied, frappe.PermissionError)
	row = frappe.db.get_value(
		"File", file, ["attached_to_doctype", "attached_to_name", "show_in_app"], as_dict=True
	)
	if (
		not row
		or row.attached_to_doctype != "Employee"
		or row.attached_to_name != employee.name
		or not row.show_in_app
	):
		frappe.throw(denied, frappe.PermissionError)
	doc = frappe.get_doc("File", file)
	try:
		content = doc.get_content()
	except Exception:
		frappe.throw(denied, frappe.PermissionError)
	if isinstance(content, str):
		content = content.encode()
	frappe.local.response.filename = doc.file_name
	frappe.local.response.filecontent = content
	frappe.local.response.type = "download"
