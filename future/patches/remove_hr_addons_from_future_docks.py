"""Take HR Addons off the Future rail, once.

HR Addons is now its own app (`future_hr_addons`) with its own Apps-screen tile and rail. The
Future app's own dock file no longer lists it, but a saved Future dock layer (the site's, or a
user's from Manage Dock) is the whole rail for whoever it applies to, so a row naming the `HR
Addons` Sidebar there would keep it on the Future rail as well: shown twice. This removes that row
from every saved Future layer.

The `HR Addons` Sidebar record itself is left alone: it now belongs to `future_hr_addons`.

A layer left with no rows is deleted, so it falls back to the app's own rail instead of showing an
empty one."""

import frappe
from frappe.desk.doctype.dock.dock import drop_dock_caches

APP = "future"
ENTRY = {"link_type": "Sidebar", "link_to": "HR Addons"}


def execute():
	for layer in frappe.get_all("Dock", filters={"app": APP, "standard": 0}, fields=["name", "user"]):
		remove_from(layer.name, layer.user)


def remove_from(name: str, user: str | None = None) -> bool:
	"""Drop the HR Addons row from one saved Future layer; False when it does not name it."""
	named = {"parenttype": "Dock", "parent": name, **ENTRY}
	if not frappe.db.exists("Dock Item", named):
		return False

	frappe.db.delete("Dock Item", named)
	if not frappe.db.exists("Dock Item", {"parenttype": "Dock", "parent": name}):
		frappe.delete_doc("Dock", name, force=True, ignore_permissions=True)
	frappe.clear_document_cache("Dock", name)
	drop_dock_caches(user)
	return True
