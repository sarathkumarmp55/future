import frappe
from frappe.tests import IntegrationTestCase

from future.setup.sidebar_items import HIDDEN_ITEMS, hide_unused_items

SIDEBAR = "Education"


def _row(link_to, link_type="DocType"):
	"""A sidebar link row written straight to the table (no save: a standard sidebar save may export)."""
	row = frappe.get_doc(
		{
			"doctype": "Sidebar Item",
			"parent": SIDEBAR,
			"parenttype": "Sidebar",
			"parentfield": "items",
			"idx": 900,
			"type": "Link",
			"label": link_to,
			"link_type": link_type,
			"link_to": link_to,
			"hidden": 0,
		}
	)
	row.db_insert()
	return row.name


class TestSidebarItems(IntegrationTestCase):
	def setUp(self):
		if not frappe.db.exists("Sidebar", SIDEBAR):
			self.skipTest("no Education sidebar on this site")

	def test_unused_fee_links_are_hidden_and_others_stay(self):
		fees = _row("Fees")
		schedule = _row("Fee Schedule")
		invoice = _row("Sales Invoice")
		hide_unused_items()
		self.assertEqual(frappe.db.get_value("Sidebar Item", fees, "hidden"), 1)
		self.assertEqual(frappe.db.get_value("Sidebar Item", schedule, "hidden"), 1)
		self.assertEqual(frappe.db.get_value("Sidebar Item", invoice, "hidden"), 0)

	def test_running_again_changes_nothing(self):
		_row("Fee Structure")
		hide_unused_items()
		self.assertEqual(hide_unused_items(), 0)

	def test_missing_sidebar_is_skipped(self):
		self.assertEqual(hide_unused_items({"No Such Sidebar": ("Fees",)}), 0)

	def test_fees_listed(self):
		self.assertEqual(set(HIDDEN_ITEMS["Education"]), {"Fees", "Fee Structure", "Fee Schedule"})
