"""Sidebar links Edfuture does not use, hidden after every migrate.

Fees are billed as Sales Invoices from the Payment Approval Log (future.admissions), not with the
Education app's Fees / Fee Structure / Fee Schedule, so those links only lead to empty lists. The
sidebars are standard records an app update can rewrite, so this runs from after_migrate."""

import frappe

HIDDEN_ITEMS = {
	"Education": ("Fees", "Fee Structure", "Fee Schedule"),
}


def hide_unused_items(hidden=None):
	"""Set `hidden` on the listed DocType links of each sidebar that exists; returns how many changed."""
	changed = 0
	for sidebar, doctypes in (hidden or HIDDEN_ITEMS).items():
		if not frappe.db.exists("Sidebar", sidebar):
			continue
		for name in frappe.get_all(
			"Sidebar Item",
			filters={
				"parenttype": "Sidebar",
				"parent": sidebar,
				"type": "Link",
				"link_type": "DocType",
				"link_to": ["in", list(doctypes)],
				"hidden": 0,
			},
			pluck="name",
		):
			frappe.db.set_value("Sidebar Item", name, "hidden", 1, update_modified=False)
			changed += 1
	if changed:
		frappe.clear_cache()
	return changed
