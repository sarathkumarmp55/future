"""`future.patches.hr_addons_on_saved_docks` once HR Addons has its own app.

The patch already ran on live and stays registered. Running it again must never put HR Addons back
on the Future rail: it is a no-op once the `HR Addons` Sidebar belongs to another app or
`future_hr_addons` is installed. Its old behaviour is kept for a site that has neither."""

from unittest.mock import patch as mock_patch

import frappe
from frappe.desk.doctype.dock.dock import drop_dock_caches, resolve_app_dock, save_site_dock, save_user_dock
from frappe.tests import IntegrationTestCase

from future.patches import hr_addons_on_saved_docks as patch

FOUR = [
	{"link_type": "Sidebar", "link_to": name, "added": 0, "hidden": 0}
	for name in ("Leads", "Admissions", "Hostels", "Payments")
]


def rail() -> list[str]:
	return [row["link_to"] for row in resolve_app_dock(patch.APP)]


def saved_rows(user: str = "") -> list[str]:
	name = frappe.db.get_value("Dock", {"app": patch.APP, "standard": 0, "user": user}, "name")
	if not name:
		return []
	frappe.clear_document_cache("Dock", name)
	return [row.link_to for row in frappe.get_doc("Dock", name).items]


class TestHrAddonsDockPatch(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.owner = frappe.db.get_value("Sidebar", patch.ENTRY["link_to"], "app")

	def tearDown(self):
		frappe.set_user("Administrator")
		if self.owner:
			frappe.db.set_value("Sidebar", "HR Addons", "app", self.owner, update_modified=False)
		drop_dock_caches(None)

	def test_superseded_once_hr_addons_app_is_installed(self):
		if patch.HR_ADDONS_APP not in frappe.get_installed_apps():
			self.skipTest(f"{patch.HR_ADDONS_APP} is not installed")
		self.assertTrue(patch.superseded())

		save_site_dock(patch.APP, FOUR)
		save_user_dock(patch.APP, FOUR)
		patch.execute()
		self.assertNotIn("HR Addons", saved_rows())
		self.assertNotIn("HR Addons", saved_rows("Administrator"))
		self.assertNotIn("HR Addons", rail())

	def test_superseded_when_sidebar_belongs_to_another_app(self):
		if not self.owner:
			self.skipTest("no HR Addons sidebar on this site")
		frappe.db.set_value("Sidebar", "HR Addons", "app", "future_hr_addons", update_modified=False)
		with mock_patch.object(patch, "HR_ADDONS_APP", "not_installed_app"):
			self.assertTrue(patch.superseded())
			save_site_dock(patch.APP, FOUR)
			patch.execute()
		self.assertNotIn("HR Addons", saved_rows())

	def test_still_runs_on_a_site_without_the_new_app(self):
		# a site where HR Addons is still Future's: the app not installed, the sidebar future's own
		if not self.owner:
			self.skipTest("no HR Addons sidebar on this site")
		frappe.db.set_value("Sidebar", "HR Addons", "app", patch.APP, update_modified=False)
		with mock_patch.object(patch, "HR_ADDONS_APP", "not_installed_app"):
			self.assertFalse(patch.superseded())
			save_site_dock(patch.APP, FOUR)
			patch.execute()
			self.assertEqual(saved_rows(), ["Leads", "Admissions", "Hostels", "Payments", "HR Addons"])
			name = frappe.db.get_value("Dock", {"app": patch.APP, "standard": 0, "user": ""}, "name")
			self.assertFalse(patch.add_to(name))  # already there: unchanged

	def test_without_sidebar_nothing_changes(self):
		with (
			mock_patch.object(patch, "HR_ADDONS_APP", "not_installed_app"),
			mock_patch.object(patch, "ENTRY", {"link_type": "Sidebar", "link_to": "No Such Sidebar"}),
		):
			save_site_dock(patch.APP, FOUR)
			patch.execute()
		self.assertEqual(saved_rows(), ["Leads", "Admissions", "Hostels", "Payments"])
