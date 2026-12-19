"""`future.patches.remove_hr_addons_from_future_docks`: HR Addons leaves every saved Future rail
(the site's and each user's), its Sidebar stays, and other apps' docks are left alone."""

import frappe
from frappe.desk.doctype.dock.dock import drop_dock_caches, resolve_app_dock, save_site_dock, save_user_dock
from frappe.tests import IntegrationTestCase

from future.patches import hr_addons_on_saved_docks as add_patch
from future.patches import remove_hr_addons_from_future_docks as patch

FOUR = [
	{"link_type": "Sidebar", "link_to": name, "added": 0, "hidden": 0}
	for name in ("Leads", "Admissions", "Hostels", "Payments")
]


def layer(user: str = "") -> str | None:
	return frappe.db.get_value("Dock", {"app": patch.APP, "standard": 0, "user": user}, "name")


def rows(name: str) -> list[str]:
	return [row.link_to for row in frappe.get_doc("Dock", name).items]


def saved_with_hr_addons(user: str = "", items=FOUR) -> str:
	"""A saved Future layer as the earlier patch left it: HR Addons appended."""
	if user:
		save_user_dock(patch.APP, items)
	else:
		save_site_dock(patch.APP, items)
	name = layer(user)
	add_patch.add_to(name)
	frappe.clear_document_cache("Dock", name)
	return name


class TestRemoveHrAddonsFromFutureDocks(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Sidebar", "HR Addons"):
			self.skipTest("no HR Addons sidebar on this site")

	def tearDown(self):
		frappe.set_user("Administrator")
		drop_dock_caches(None)

	def test_site_and_user_layers_lose_hr_addons(self):
		site = saved_with_hr_addons()
		user = saved_with_hr_addons("Administrator")
		self.assertIn("HR Addons", rows(site))
		self.assertIn("HR Addons", rows(user))

		patch.execute()

		self.assertEqual(rows(site), ["Leads", "Admissions", "Hostels", "Payments"])
		self.assertEqual(rows(user), ["Leads", "Admissions", "Hostels", "Payments"])
		self.assertNotIn("HR Addons", [row["link_to"] for row in resolve_app_dock(patch.APP)])
		# the sidebar record itself stays
		self.assertTrue(frappe.db.exists("Sidebar", "HR Addons"))

	def test_runs_twice_without_change(self):
		site = saved_with_hr_addons()
		patch.execute()
		self.assertFalse(patch.remove_from(site))
		patch.execute()
		self.assertEqual(rows(site), ["Leads", "Admissions", "Hostels", "Payments"])

	def test_layer_left_empty_is_deleted(self):
		site = saved_with_hr_addons(items=[])
		self.assertEqual(rows(site), ["HR Addons"])
		patch.execute()
		self.assertFalse(frappe.db.exists("Dock", site))

	def test_app_docks_untouched(self):
		saved_with_hr_addons()
		before = frappe.get_all(
			"Dock Item",
			filters={"parenttype": "Dock", "parent": ["in", ["future", "future_hr_addons"]]},
			fields=["parent", "link_to"],
			order_by="parent, idx",
		)
		patch.execute()
		after = frappe.get_all(
			"Dock Item",
			filters={"parenttype": "Dock", "parent": ["in", ["future", "future_hr_addons"]]},
			fields=["parent", "link_to"],
			order_by="parent, idx",
		)
		self.assertEqual(before, after)
		if "future_hr_addons" in frappe.get_installed_apps():
			self.assertIn("HR Addons", [row["link_to"] for row in resolve_app_dock("future_hr_addons")])
