import frappe
from frappe.desk.doctype.dock.dock import (
	resolve_app_dock,
	save_site_dock,
	save_user_dock,
)
from frappe.tests import IntegrationTestCase

from future.patches import hr_addons_on_saved_docks as patch

FOUR = [
	{"link_type": "Sidebar", "link_to": name, "added": 0, "hidden": 0}
	for name in ("Leads", "Admissions", "Hostels", "Payments")
]


def rail() -> list[str]:
	return [row["link_to"] for row in resolve_app_dock(patch.APP)]


class TestHrAddonsDockPatch(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def test_saved_site_rail_gets_hr_addons_once(self):
		save_site_dock(patch.APP, FOUR)
		self.assertNotIn("HR Addons", rail())  # the live symptom: a saved rail hides new app entries

		patch.execute()
		self.assertEqual(rail(), ["Leads", "Admissions", "Hostels", "Payments", "HR Addons"])

		name = frappe.get_all(
			"Dock", {"app": patch.APP, "standard": 0, "user": ("in", ("", None))}, pluck="name"
		)
		self.assertFalse(patch.add_to(name[0]))  # already there: unchanged

	def test_saved_user_rail_gets_hr_addons(self):
		save_user_dock(patch.APP, FOUR)
		self.assertNotIn("HR Addons", rail())
		patch.execute()
		self.assertIn("HR Addons", rail())

	def test_app_dock_row_lost_in_place_comes_back(self):
		# what a deleted-and-recreated sidebar leaves behind: the row gone, `modified` unchanged
		frappe.db.delete("Dock Item", {"parenttype": "Dock", "parent": "future", **patch.ENTRY})
		frappe.clear_cache()
		self.assertNotIn("HR Addons", rail())
		patch.execute()
		self.assertIn("HR Addons", rail())

	def test_without_saved_rail_nothing_changes(self):
		for name in frappe.get_all("Dock", {"app": patch.APP, "standard": 0}, pluck="name"):
			frappe.delete_doc("Dock", name, force=True, ignore_permissions=True)
		patch.execute()
		self.assertFalse(frappe.get_all("Dock", {"app": patch.APP, "standard": 0}))
		self.assertIn("HR Addons", rail())
