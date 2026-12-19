"""Put HR Addons on the Future rail, once.

Two things keep it off a site's rail even though the app's dock file lists it:
- The app's own Future dock row can be missing it. Deleting the HR Addons sidebar (for example by
  orphan cleanup on a branch switch) removes its dock rows in place without touching the dock's
  `modified`, so the next migrate sees the file as "not newer" and never puts the row back. The
  app's dock is therefore re-imported from its file (forced).
- Frappe v16 treats a saved dock layer (the site's or a user's, from Manage Dock) as the whole
  rail: an entry the app ships later does not appear on it. HR Addons is added as a reference row
  to each saved Future layer that does not name it yet.

It runs once (patches.txt), so a user who removes it afterwards keeps their choice.

Superseded: HR Addons now has its own app (`future_hr_addons`) with its own rail, and
`future.patches.remove_hr_addons_from_future_docks` takes it off the Future rail. It stays
registered because it already ran on live, and does nothing when run again once the sidebar
belongs to another app or that app is installed."""

import frappe
from frappe.modules.import_file import import_file_by_path

APP = "future"
HR_ADDONS_APP = "future_hr_addons"
ENTRY = {"link_type": "Sidebar", "link_to": "HR Addons"}


def execute():
	if superseded():
		return
	if not frappe.db.exists("Sidebar", ENTRY["link_to"]):
		return
	reload_app_dock()
	for name in frappe.get_all("Dock", filters={"app": APP, "standard": 0}, pluck="name"):
		add_to(name)


def superseded() -> bool:
	"""True once HR Addons has moved to its own app: never put it back on the Future rail."""
	if HR_ADDONS_APP in frappe.get_installed_apps():
		return True
	owner = frappe.db.get_value("Sidebar", ENTRY["link_to"], "app")
	return bool(owner) and owner != APP


def reload_app_dock() -> None:
	"""Re-import the app's own dock from its file, whatever the stored `modified` says."""
	name = frappe.db.get_value("Dock", {"app": APP, "standard": 1}, "name")
	if not name:
		return
	path = frappe.get_doc("Dock", name).exported_file_path()
	import_file_by_path(path, force=True)
	frappe.clear_document_cache("Dock", name)
	frappe.clear_cache()


def has_entry(doc) -> bool:
	return any(row.link_type == ENTRY["link_type"] and row.link_to == ENTRY["link_to"] for row in doc.items)


def add_to(name: str) -> bool:
	"""Append HR Addons to one saved dock layer; False when it already names it."""
	doc = frappe.get_doc("Dock", name)
	if has_entry(doc):
		return False
	doc.append("items", {**ENTRY, "added": 0, "hidden": 0})
	doc.flags.ignore_permissions = True
	doc.save()
	return True
