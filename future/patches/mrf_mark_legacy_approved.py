"""Mark the requisitions HR approved under plain HRMS (Open & Approved, Filled, On Hold) as approved, once.

The MRF flow lets a requisition be Filled or go back to Open & Approved only once it was approved
(future.hr.mrf.flow._approved), and marks its approvals with custom_was_approved. Rows approved before
the flow existed have no mark and no TAT due date; they get the mark only. The TAT due date stays empty
on purpose: filling it would make the daily check (future.hr.mrf.daily) send them past-TAT alerts and
show them overdue in the app."""

import frappe
from frappe.modules.utils import sync_customizations

DOCTYPE = "Job Requisition"
STATUSES = ("Open & Approved", "Filled", "On Hold")


def execute():
	if not frappe.db.has_column(DOCTYPE, "custom_was_approved"):
		sync_customizations("future")  # patches run before migrate syncs the app's custom fields
	frappe.db.set_value(
		DOCTYPE,
		{"status": ("in", STATUSES), "custom_was_approved": ("!=", 1)},
		"custom_was_approved",
		1,
		update_modified=False,
	)
