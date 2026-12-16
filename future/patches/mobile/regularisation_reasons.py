import frappe

# (reason, needs_punch_type, counts_toward_limit); the list order is the sort order
REASONS = (
	("Missed Punch (IN / OUT)", 1, 1),
	("Biometric Device Malfunction", 0, 1),
	("Network / Technical Issues", 0, 1),
	("Official Meeting / Client Visit", 0, 0),
	("Field Work / Site Visit", 0, 0),
	("Inter-Branch Visit", 0, 0),
)


def execute():
	"""The six regularisation reasons. Safe to run again: only adds what is missing, so an HR edit
	(disabled, reordered, flags changed) is kept."""
	for order, (reason, needs_punch_type, counts) in enumerate(REASONS, start=1):
		if frappe.db.exists("Regularisation Reason", reason):
			continue
		frappe.get_doc(
			{
				"doctype": "Regularisation Reason",
				"reason": reason,
				"needs_punch_type": needs_punch_type,
				"counts_toward_limit": counts,
				"enabled": 1,
				"sort_order": order,
			}
		).insert(ignore_permissions=True)
