import frappe
from frappe.utils import add_days, today

from future.mobile.utils.approvers import EXPENSE_ROUTING, reroute_in_batches

# Claims posted longer ago than this are left alone: re-routing them would only notify approvers
# about long-forgotten claims. audit_expense_routing still lists them for HR. Longer than the leave
# and shift windows: a claim's posting date is when it was filed, not when the expense ended.
POSTED_DAYS_AGO = 90
BATCH_SIZE = 100


def execute():
	"""Open draft Expense Claims (docstatus 0, approval_status Draft) already routed to someone who
	is no longer one of the employee's legitimate expense approvers (routing changed before hr_api
	re-routed claims on routing changes) appear in no app queue. Move them to the employee's
	current default expense approver, as a routing change now does. As
	reroute_orphaned_leave_applications:

	- Idempotent: a second run finds nothing to move. Runs with in_patch set, a privileged context.
	- Only claims whose posting_date is at most POSTED_DAYS_AGO days in the past.
	- In batches of BATCH_SIZE, each committed (not under tests).
	- A claim that cannot be saved is rolled back to its own savepoint, logged in the Error Log and
	  skipped (reroute_open), so it never fails the migrate.
	- Claims whose employee has no expense approver left stay as they are (and are logged); HR finds
	  them, and the older claims, with future.mobile.utils.approvers.audit_expense_routing."""
	names = frappe.get_all(
		"Expense Claim",
		filters={
			**EXPENSE_ROUTING.open_filters,
			"posting_date": (">=", add_days(today(), -POSTED_DAYS_AGO)),
		},
		pluck="name",
		order_by="name asc",
	)
	reroute_in_batches(EXPENSE_ROUTING, names, BATCH_SIZE)
