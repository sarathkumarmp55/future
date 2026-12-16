"""Lead "Created By" (custom_created_by): who created or uploaded the lead.

Lead Owner changes on every reassignment; the document owner never changes but is not a column the
Lead list can show or filter beside Lead Owner. This field copies it once, so both sit side by side."""

import frappe


def set_created_by(doc, method=None):
	if not doc.get("custom_created_by"):
		doc.custom_created_by = doc.get("owner") or frappe.session.user
